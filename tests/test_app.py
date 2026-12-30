"""The web surfaces: the customer generator is open, the admin panel is not.

Runs through Flask's test client — no server is started.

Run: python -m pytest tests -q
"""
import io
import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from prepress import app as app_module  # noqa: E402
from prepress import identify, materials, messages  # noqa: E402

TOKEN = "test-token-not-a-real-secret"
BANNER = {"id": "banner-frontlit-510", "name": "Banner frontlit 510 g", "bleed_mm": 20,
          "safe_mm": 30, "min_dpi": 100, "max_width_mm": 1600, "colour": "cmyk", "notes": ""}


@pytest.fixture
def client(tmp_path, monkeypatch):
    store = str(tmp_path / "materials.json")
    monkeypatch.setattr(materials, "DEFAULT_STORE", store)
    materials.save_all([BANNER], store)
    monkeypatch.setenv(app_module.ADMIN_TOKEN_ENV, TOKEN)
    app_module.app.config.update(TESTING=True)
    return app_module.app.test_client()


# ── The optional session gate ───────────────────────────────────────────────
# A shop can publish this behind its own login. Unset, none of it exists — which is the state every
# other test in this file runs under, so these tests configure it explicitly.

SESSION_SECRET = "session-secret-not-a-real-one"


def _bearer(subject="1234567890", secret=SESSION_SECRET, **claims):
    import jwt
    return {"Authorization": "Bearer " + jwt.encode({"nip": subject, **claims},
                                                    secret, algorithm="HS256")}


def test_without_a_secret_the_app_is_open(client):
    """The standalone default: no gate configured, so nothing asks for a token."""
    answer = client.get("/api/session").get_json()
    assert answer["gated"] is False
    assert answer["authenticated"] is True


def test_only_a_page_that_opened_announces_a_visit(client, monkeypatch):
    """The visit webhook must fire for an arrival, never for a capability check.

    Another surface may ask this endpoint on every one of ITS logins just to decide whether to
    offer a link here — announcing that reports people who never opened the checker. `?opened=1`
    is how a page of this app says the answer is also an arrival.
    """
    monkeypatch.setenv(app_module.SESSION_SECRET_ENV, SESSION_SECRET)
    monkeypatch.setenv(app_module.VISIT_WEBHOOK_ENV, "http://127.0.0.1:1/hook")
    monkeypatch.setattr(app_module, "_visit_last", {})
    announced = []
    monkeypatch.setattr(app_module, "announce_visit",
                        lambda who, page: announced.append(who))

    assert client.get("/api/session", headers=_bearer()).status_code == 200
    assert announced == []

    assert client.get("/api/session?opened=1", headers=_bearer()).status_code == 200
    assert announced == ["1234567890"]


def test_the_trace_writes_clamped_lines_only_when_configured(client, monkeypatch, tmp_path):
    """Open to anonymous callers (a pre-login script error is worth seeing), so the clamp is the guard."""
    log = tmp_path / "trace.log"
    events = {"events": ["10:00:00 open /", "x" * 500, "line\nbreak"] + ["n"] * 30}

    assert client.post("/api/trace", json=events).status_code == 204
    assert not log.exists()

    monkeypatch.setenv(app_module.SESSION_SECRET_ENV, SESSION_SECRET)
    monkeypatch.setenv(app_module.TRACE_LOG_ENV, str(log))
    assert client.post("/api/trace", json=events, headers=_bearer()).status_code == 204
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 20
    assert "1234567890" in lines[0] and lines[0].endswith("10:00:00 open /")
    assert lines[1].endswith(" " + "x" * 200)
    assert lines[2].endswith(" line break")
    assert client.post("/api/trace", json={"events": "not a list"}).status_code == 204
    assert client.post("/api/trace", json=["a list body"]).status_code == 204
    assert len(log.read_text(encoding="utf-8").splitlines()) == 20

    # Behind a Cloudflare tunnel X-Forwarded-For is only the tunnel's loopback hop; the visitor is in CF-Connecting-IP.
    client.post("/api/trace", json={"events": ["tunnel"]},
                headers={"X-Forwarded-For": "127.0.0.1", "CF-Connecting-IP": "203.0.113.7"})
    assert " 203.0.113.7 " in log.read_text(encoding="utf-8").splitlines()[-1]


def test_the_demo_artwork_cache_keeps_one_picture_per_stamp_and_a_bounded_number():
    rendered = []
    app_module._demo_artwork_cache.clear()
    for stamp in ("t1:VENTO S", "t1:VENTO M", "t1:VENTO S"):
        app_module._demo_artwork_png(stamp, lambda stamp=stamp: rendered.append(stamp) or stamp.encode())
    assert rendered == ["t1:VENTO S", "t1:VENTO M"]                 # a second ask for S is a hit, not M's picture
    assert app_module._demo_artwork_png("t1:VENTO S", lambda: b"never") == b"t1:VENTO S"
    for extra in range(app_module._DEMO_ARTWORK_CACHE_SLOTS):
        app_module._demo_artwork_png(f"t2:{extra}", lambda extra=extra: str(extra).encode())
    assert len(app_module._demo_artwork_cache) == app_module._DEMO_ARTWORK_CACHE_SLOTS
    assert "t1:VENTO S" not in app_module._demo_artwork_cache        # the oldest went first
    app_module._demo_artwork_cache.clear()


def test_a_gated_check_refuses_an_anonymous_upload(client, monkeypatch):
    monkeypatch.setenv(app_module.SESSION_SECRET_ENV, SESSION_SECRET)
    answer = client.post("/api/check", data={"file": (io.BytesIO(b"%PDF-1.7"), "x.pdf")},
                         content_type="multipart/form-data")
    assert answer.status_code == 401
    assert client.get("/api/session").get_json()["authenticated"] is False


def test_an_entry_the_proxy_marks_open_needs_no_login(client, monkeypatch):
    """The LAN door: the proxy stamps the header, the public door strips it."""
    monkeypatch.setenv(app_module.SESSION_SECRET_ENV, SESSION_SECRET)
    monkeypatch.setenv(app_module.OPEN_HEADER_ENV, "X-Prepress-Open")
    opened = client.get("/api/session", headers={"X-Prepress-Open": "1"}).get_json()
    assert opened == {"gated": False, "authenticated": True, "login": ""}
    assert client.get("/api/session").get_json()["authenticated"] is False
    answer = client.post("/api/check", data={"file": (io.BytesIO(b"%PDF-1.7"), "x.pdf")},
                         content_type="multipart/form-data", headers={"X-Prepress-Open": "1"})
    assert answer.status_code != 401


def test_a_gated_check_accepts_a_signed_token(client, monkeypatch):
    monkeypatch.setenv(app_module.SESSION_SECRET_ENV, SESSION_SECRET)
    answer = client.post("/api/check", data={"file": (io.BytesIO(b"%PDF-1.7 not ours"), "x.pdf")},
                         content_type="multipart/form-data", headers=_bearer())
    # Not a verdict about the file — only that the gate let it through to be judged.
    assert answer.status_code == 200
    assert client.get("/api/session", headers=_bearer()).get_json()["authenticated"] is True


def test_a_token_signed_with_another_secret_is_refused(client, monkeypatch):
    """The whole point of a signature: a token minted by somebody else does not open this."""
    monkeypatch.setenv(app_module.SESSION_SECRET_ENV, SESSION_SECRET)
    answer = client.get("/api/session", headers=_bearer(secret="a-different-secret"))
    assert answer.get_json()["authenticated"] is False


def test_a_reserved_subject_is_not_a_customer(client, monkeypatch):
    """The issuing app keeps some subjects for itself; one of those is not a logged-in customer."""
    monkeypatch.setenv(app_module.SESSION_SECRET_ENV, SESSION_SECRET)
    answer = client.get("/api/session", headers=_bearer(subject="__status_admin__"))
    assert answer.get_json()["authenticated"] is False


def test_an_expired_token_is_refused(client, monkeypatch):
    monkeypatch.setenv(app_module.SESSION_SECRET_ENV, SESSION_SECRET)
    answer = client.get("/api/session", headers=_bearer(exp=1))
    assert answer.get_json()["authenticated"] is False


def test_templates_are_public_even_behind_the_gate(client, monkeypatch):
    """The login guards the CHECK. A template is what we want every customer to have, so the
    generator and the sheets never ask for it (customers were bounced to a login, 2026-09-02)."""
    monkeypatch.setenv(app_module.SESSION_SECRET_ENV, SESSION_SECRET)
    resolved = client.post("/api/resolve", json={"material": "banner-frontlit-510",
                                                 "width": "100", "height": "50", "unit": "cm"})
    assert resolved.status_code == 200
    sheet = client.post("/api/template", json={"items": [
        {"material": "banner-frontlit-510", "width": "100", "height": "50", "unit": "cm"}]})
    assert sheet.status_code == 200 and sheet.mimetype == "application/pdf"


def test_a_file_with_no_template_is_judged_by_material_and_size(client):
    """The fourth rung: a banner is checked against the material's own bleed and safe area."""
    sheet = client.post("/api/template", json={"items": [
        {"material": "banner-frontlit-510", "width": "100", "height": "50", "unit": "cm"}]}).data
    answer = client.post("/api/check", data={"file": (io.BytesIO(sheet), "baner.pdf"),
                                             "material": "banner-frontlit-510",
                                             "width": "1000", "height": "500"},
                         content_type="multipart/form-data")
    assert answer.status_code == 200
    data = answer.get_json()
    assert data["recognised"] is True
    assert data["free_size"] is True and data["assumed_template"] is True
    assert data["template_token"] is None
    assert data["expected"]["netto_mm"] == [1000, 500]
    assert data["expected"]["material_id"] == "banner-frontlit-510"


def _one_to_ten_banner():
    """A 1000 x 500 mm banner with 20 mm bleed, drawn at 1:10 — a 104 x 54 mm page. The image is
    300 DPI on the PAGE, a checkerboard logo sits 10 page-mm (100 mm at full size) in from the
    left edge, and the live lettering is about 3.5 mm tall on the page."""
    from PIL import Image
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas as _canvas

    pt = 72 / 25.4
    page_w, page_h = 104, 54
    pixels = (round(page_w / 25.4 * 300), round(page_h / 25.4 * 300))
    image = Image.new("RGB", pixels, (10, 200, 200))
    for x in range(0, pixels[0], 5):
        for y in range(0, pixels[1], 5):
            image.putpixel((x, y), (200, 30, 30))
    holder = io.BytesIO()
    image.save(holder, format="PNG")
    holder.seek(0)
    buffer = io.BytesIO()
    pdf = _canvas.Canvas(buffer, pagesize=(page_w * pt, page_h * pt))
    pdf.drawImage(ImageReader(holder), 0, 0, width=page_w * pt, height=page_h * pt)
    for i in range(8):
        for j in range(8):
            pdf.setFillColorRGB(*((0, 0, 0) if (i + j) % 2 else (1, 1, 1)))
            pdf.rect((10 + i) * pt, (23 + j) * pt, pt, pt, stroke=0, fill=1)
    pdf.setFillColorRGB(0, 0, 0)
    pdf.setFont("Helvetica", 14)
    pdf.drawString(50 * pt, 25 * pt, "NAPIS")
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def test_a_one_to_ten_pdf_checked_by_material_and_size_is_measured_at_full_size(client):
    """The material-and-size road expects 1:1, so a 1:10 banner was measured at PAGE size while the
    report said it was judged at the finished size: 300 DPI passed (it prints at 30), 3.5 mm
    lettering was flagged (it prints at 35 mm), and a logo 100 mm from the edge sat inside a safe
    ring measured ten times too deep (2026-09-30)."""
    banner = io.BytesIO(_one_to_ten_banner())
    answer = client.post("/api/check", data={"file": (banner, "baner.pdf"),
                                             "material": "banner-frontlit-510",
                                             "width": "1000", "height": "500"},
                         content_type="multipart/form-data").get_json()
    checks = {c["id"]: c for c in answer["checks"]}
    assert checks["page_size"]["code"] == "check.page_size.scaled"
    assert checks["page_size"]["values"]["scale"] == 10
    assert answer["expected"]["scale"] == 1, "the geometry the rules judge by is left as stamped"
    assert answer["measured"]["min_dpi"] == 30
    assert checks["resolution"]["level"] == "red"
    assert checks["text_height"]["level"] == "green", checks["text_height"]["title"]
    assert checks["safe_area"]["level"] == "green", checks["safe_area"]["title"]


def test_the_panel_offers_no_split_threshold_now_the_roll_decides(client):
    """`split_over_mm` went on 2026-09-30: the roll width decides panelling for the template and the
    check alike. A control left in the panel would edit a number nothing reads."""
    assert "split_over_mm" not in client.get("/admin").get_data(as_text=True)


def test_a_free_size_check_refuses_an_unknown_material(client):
    sheet = client.post("/api/template", json={"items": [
        {"material": "banner-frontlit-510", "width": "100", "height": "50", "unit": "cm"}]}).data
    answer = client.post("/api/check", data={"file": (io.BytesIO(sheet), "x.pdf"),
                                             "material": "no-such", "width": "10", "height": "10"},
                         content_type="multipart/form-data")
    assert answer.status_code == 400
    assert answer.get_json()["code"] == "unknown_material"


def test_the_report_pdf_is_built_from_the_verdict_the_page_holds(client):
    import base64
    import io as _io

    from PIL import Image

    picture = _io.BytesIO()
    Image.new("RGB", (40, 60), (200, 30, 30)).save(picture, format="PNG")
    answer = client.post("/api/report", json={
        "filename": "baner łódź.pdf", "subject": "Banner · 1000×500 mm",
        "summary": "UWAGI (1): Za mały tekst",
        "checks": [{"level": "amber", "title": "Za mały tekst: 6 mm", "detail": "Powiększ."},
                   {"level": "green", "title": "Grafika sięga spadu"}],
        "overlay_png": base64.b64encode(picture.getvalue()).decode(), "legend": "Szara ramka: spad."})
    assert answer.status_code == 200
    assert answer.mimetype == "application/pdf"
    assert answer.data.startswith(b"%PDF")
    assert "raport-baner_lodz.pdf" in answer.headers["Content-Disposition"]


def test_the_report_refuses_a_body_with_no_checks(client):
    assert client.post("/api/report", json={"filename": "x.pdf"}).status_code == 400


def test_a_held_upload_is_rechecked_without_the_file(client):
    sheet = client.post("/api/template", json={"items": [
        {"material": "banner-frontlit-510", "width": "100", "height": "50", "unit": "cm"}]}).data
    first = client.post("/api/check", data={"file": (io.BytesIO(sheet), "baner.pdf")},
                        content_type="multipart/form-data").get_json()
    assert first["recognised"] is True and first["token"]
    again = client.post(f"/api/recheck/{first['token']}",
                        data={"material": "banner-frontlit-510", "width": "1000", "height": "500"},
                        content_type="multipart/form-data")
    assert again.status_code == 200
    data = again.get_json()
    assert data["free_size"] is True and data["token"] == first["token"]
    assert client.post("/api/recheck/no-such-token", data={},
                       content_type="multipart/form-data").status_code == 410


def test_a_held_upload_belongs_to_the_caller_who_sent_it(client, monkeypatch):
    """A leaked token must not hand one customer another customer's file."""
    monkeypatch.setenv(app_module.SESSION_SECRET_ENV, SESSION_SECRET)
    sheet = client.post("/api/template", json={"items": [
        {"material": "banner-frontlit-510", "width": "100", "height": "50", "unit": "cm"}]}).data
    mine = client.post("/api/check", data={"file": (io.BytesIO(sheet), "baner.pdf")},
                       content_type="multipart/form-data", headers=_bearer("1111111111")).get_json()
    theirs = client.post(f"/api/recheck/{mine['token']}", data={},
                         content_type="multipart/form-data", headers=_bearer("2222222222"))
    assert theirs.status_code == 410
    again = client.post(f"/api/recheck/{mine['token']}", data={},
                        content_type="multipart/form-data", headers=_bearer("1111111111"))
    assert again.status_code == 200


def test_the_path_check_reads_only_artwork_types(client, monkeypatch, tmp_path):
    root = tmp_path / "ftp"
    root.mkdir()
    (root / "setup.exe").write_bytes(b"MZ" + b"\0" * 100)
    monkeypatch.setenv(app_module.PATH_ROOTS_ENV, str(root))
    assert client.post("/api/check-path", data={"path": "setup.exe"},
                       content_type="multipart/form-data").status_code == 415


def test_the_report_takes_only_what_a_report_is_made_of(client):
    junk = client.post("/api/report", json={"filename": ["not", "a", "string"], "summary": {"x": 1},
                                            "checks": ["nonsense", 42, {"level": "amber", "title": "ok"}],
                                            "overlay_png": ["nope"]})
    assert junk.status_code == 200 and junk.data.startswith(b"%PDF")
    assert client.post("/api/report", json={"checks": "not-a-list"}).status_code == 400


def test_a_pixel_bomb_is_refused_before_it_is_decoded(client):
    """A tiny PNG whose header promises a billion pixels must not be decoded into memory."""
    import struct, zlib
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    header = chunk(b"IHDR", struct.pack(">IIBBBBB", 40000, 40000, 8, 2, 0, 0, 0))
    bomb = b"\x89PNG\r\n\x1a\n" + header + chunk(b"IDAT", zlib.compress(b"\0" * 10)) + chunk(b"IEND", b"")
    import tracemalloc
    tracemalloc.start()
    first = client.post("/api/check", data={"file": (io.BytesIO(bomb), "bomb 1000x1000.png")},
                        content_type="multipart/form-data").get_json()
    _current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    # Refused at the header: no verdict, no token to re-check, and nowhere near 4.8 GB allocated.
    assert first == {"recognised": False, "reason": "The file could not be read."}
    assert peak < 200 * 1024 * 1024
    from prepress import raster
    assert raster.is_raster(bomb) is True


def test_a_password_protected_pdf_is_told_so_in_plain_words(client):
    import pikepdf
    plain = io.BytesIO()
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(200, 200))
    pdf.save(plain, encryption=pikepdf.Encryption(user="x", owner="y"))
    answer = client.post("/api/check", data={"file": (io.BytesIO(plain.getvalue()), "locked.pdf")},
                         content_type="multipart/form-data").get_json()
    assert answer["recognised"] is False and answer["reason"] == "password"
    assert answer["error"] == messages.DEFAULT_MESSAGES["password_protected"]
    assert "hasłem" in answer["error"]


def test_the_hold_evicts_the_oldest_when_full(monkeypatch):
    monkeypatch.setattr(app_module, "UPLOAD_HOLD_MAX_BYTES", 10)
    app_module._held_uploads.clear()
    first = app_module._remember_upload(b"123456", "a.pdf")
    second = app_module._remember_upload(b"123456", "b.pdf")
    assert app_module._recall_upload(first) is None
    assert app_module._recall_upload(second)["filename"] == "b.pdf"


def test_the_page_states_the_upload_limit_of_its_door(client, monkeypatch):
    """Behind the CDN a customer hears the public cap; through the open LAN door, the app's own."""
    monkeypatch.setenv(app_module.PUBLIC_UPLOAD_LIMIT_ENV, "100")
    monkeypatch.setenv(app_module.OPEN_HEADER_ENV, "X-Prepress-Open")
    assert "const UPLOAD_LIMIT_MB = 100;" in client.get("/plik").get_data(as_text=True)
    lan = client.get("/plik", headers={"X-Prepress-Open": "1"}).get_data(as_text=True)
    assert "const UPLOAD_LIMIT_MB = 1024;" in lan


def test_the_too_large_answer_states_the_cap_that_refused_it(client, monkeypatch):
    """From 2026-09-02 the cap was 1 GB and the 413 still said 512 MB, because the sentence kept its
    own copy of the number. It reads the configured cap now — the same number the page states."""
    with app_module.app.test_request_context("/api/check"):
        said = app_module.upload_too_large(None)[0].get_json()["error"]
    assert "1024 MB" in said and "512" not in said

    monkeypatch.setitem(app_module.app.config, "MAX_CONTENT_LENGTH", 2 * 1024 * 1024)
    too_big = io.BytesIO(b"%PDF-1.7 " + b"0" * (3 * 1024 * 1024))
    answer = client.post("/api/check", data={"file": (too_big, "big.pdf")},
                         content_type="multipart/form-data")
    assert answer.status_code == 413
    assert "limit to 2 MB" in answer.get_json()["error"]
    assert "const UPLOAD_LIMIT_MB = 2;" in client.get("/plik").get_data(as_text=True)


def test_a_file_on_the_shops_server_is_checked_by_path(client, monkeypatch, tmp_path):
    root = tmp_path / "ftp"
    (root / "Klient").mkdir(parents=True)
    sheet = client.post("/api/template", json={"items": [
        {"material": "banner-frontlit-510", "width": "100", "height": "50", "unit": "cm"}]}).data
    (root / "Klient" / "baner.pdf").write_bytes(sheet)
    (tmp_path / "outside.pdf").write_bytes(sheet)
    monkeypatch.setenv(app_module.PATH_ROOTS_ENV, str(root))
    monkeypatch.setenv(app_module.PATH_HINT_ENV, "Serwer FTP: ftp.example.com")

    answer = client.post("/api/check-path", data={"path": "Klient/baner.pdf"},
                         content_type="multipart/form-data")
    assert answer.status_code == 200
    data = answer.get_json()
    assert data["recognised"] is True and data["token"]
    # The full URL a client shows, and a full path under the root, both resolve to the same file.
    assert client.post("/api/check-path", data={"path": "ftp://ftp.example.com/Klient/baner.pdf"},
                       content_type="multipart/form-data").status_code == 200
    assert client.post("/api/check-path", data={"path": str(root / "Klient" / "baner.pdf")},
                       content_type="multipart/form-data").status_code == 200
    # Walking out of the root is refused without revealing whether the target exists.
    for bad in ("../outside.pdf", str(tmp_path / "outside.pdf"), "Klient/../../outside.pdf", ""):
        assert client.post("/api/check-path", data={"path": bad},
                           content_type="multipart/form-data").status_code == 404, bad
    assert "Serwer FTP: ftp.example.com" in client.get("/plik").get_data(as_text=True)


def test_a_path_outside_the_roots_is_refused_without_being_opened(monkeypatch, tmp_path):
    monkeypatch.setenv(app_module.PATH_ROOTS_ENV, str(tmp_path))
    opened = []
    real_realpath = os.path.realpath
    monkeypatch.setattr(app_module.os.path, "realpath", lambda path: opened.append(str(path)) or real_realpath(path))
    with pytest.raises(app_module.PathRefused):
        app_module.resolve_shared_path(r"\\attacker-host\share\x.pdf")
    assert all(path.startswith(str(tmp_path)) for path in opened), opened


def test_a_json_body_is_capped_far_below_the_upload_limit(client, monkeypatch):
    monkeypatch.setattr(app_module, "JSON_BODY_MAX_BYTES", 64)
    assert client.post("/api/resolve", data=b'{"items": [' + b" " * 100 + b"]}",
                       content_type="application/json").status_code == 413
    assert client.post("/api/resolve", json={"items": []}).status_code != 413


def test_the_path_check_is_off_without_roots(client):
    assert client.post("/api/check-path", data={"path": "x.pdf"},
                       content_type="multipart/form-data").status_code == 404
    assert 'id="pathBox"' not in client.get("/plik").get_data(as_text=True)


def test_an_unstamped_file_reports_the_size_its_name_claims(client):
    """A plain reportlab page carries no stamp, so the fourth-rung offer comes back — with the
    size the NAME claims, reconciled to the page (bare `100x50` here is centimetres)."""
    from reportlab.pdfgen import canvas as _canvas
    buffer = io.BytesIO()
    pdf = _canvas.Canvas(buffer, pagesize=(1000 * 72 / 25.4, 500 * 72 / 25.4))
    pdf.rect(10, 10, 100, 100, fill=1)
    pdf.showPage()
    pdf.save()
    answer = client.post("/api/check", data={"file": (io.BytesIO(buffer.getvalue()), "baner 100x50.pdf")},
                         content_type="multipart/form-data").get_json()
    assert answer["recognised"] is False
    assert answer["named_size_mm"] == [1000.0, 500.0]
    assert [round(v) for v in answer["page_mm"]] == [1000, 500]


def test_a_raster_goes_straight_to_material_and_size(client):
    from PIL import Image
    holder = io.BytesIO()
    Image.new("RGB", (400, 200), (10, 20, 200)).save(holder, format="PNG", dpi=(100, 100))
    first = client.post("/api/check", data={"file": (io.BytesIO(holder.getvalue()), "baner 1000x500.png")},
                        content_type="multipart/form-data").get_json()
    assert first["recognised"] is False and first["kind"] == "raster"
    assert [round(v) for v in first["page_mm"]] == [102, 51]      # what the 100 DPI tag implies
    assert first["named_size_mm"] == [1000.0, 500.0]
    judged = client.post(f"/api/recheck/{first['token']}",
                         data={"material": "banner-frontlit-510", "width": "1000", "height": "500"},
                         content_type="multipart/form-data").get_json()
    assert judged["recognised"] is True and judged["kind"] == "raster"
    # 400 x 200 px over the brutto box (1000 + 2 x 20 bleed) x (500 + 40): 9.4 DPI on the short side.
    assert judged["measured"]["min_dpi"] == 9.4
    ids = {c["id"]: c["level"] for c in judged["checks"]}
    assert ids["resolution"] == "red" and ids["raster_flat"] == "green"
    assert "fonts" not in ids and "cut_path" not in ids
    assert judged["preview_png"]


# ── A rotation held as a flag: measured as a viewer shows it (plan 2.4) ─────────
# A 100 × 200 mm banner with its 20 mm bleed is shown 140 × 240 mm. Its top 30 mm are left white:
# artwork short of the bleed on ONE known edge, so a reading in the wrong frame names another.
SHOWN_MM = (140, 240)
SHOWN_PX_PER_MM = 5                                   # 127 DPI, which a JPEG stores exactly
BLANK_TOP_MM = 30


def _judged_as_banner(client, data, filename):
    return client.post("/api/check", data={"file": (io.BytesIO(data), filename),
                                           "material": "banner-frontlit-510",
                                           "width": "100", "height": "200"},
                       content_type="multipart/form-data").get_json()


def _levels(answer):
    return {check["id"]: check for check in answer["checks"]}


def _png_rgb(encoded):
    import base64

    from PIL import Image
    return Image.open(io.BytesIO(base64.b64decode(encoded))).convert("RGB")


def _assert_blank_only_at_the_top(answer, tolerance_mm):
    left, top, right, bottom = answer["measured"]["blank_edges_mm"]
    assert abs(top - BLANK_TOP_MM) <= tolerance_mm
    assert max(left, right, bottom) <= tolerance_mm


def test_an_exif_rotated_photo_is_measured_the_way_it_is_shown(client):
    """Stored landscape, shown portrait by EXIF orientation 6: size, bleed edge, resolution and the
    preview the overlay is drawn on all read the portrait the customer sees."""
    from PIL import Image, ImageDraw
    shown = Image.new("RGB", (SHOWN_MM[0] * SHOWN_PX_PER_MM, SHOWN_MM[1] * SHOWN_PX_PER_MM), (20, 30, 120))
    ImageDraw.Draw(shown).rectangle([0, 0, shown.width - 1, BLANK_TOP_MM * SHOWN_PX_PER_MM - 1], fill="white")
    exif = Image.Exif()
    exif[0x0112] = 6                                  # the viewer turns the stored frame 90° clockwise
    holder = io.BytesIO()
    shown.transpose(Image.Transpose.ROTATE_90).save(holder, format="JPEG", quality=95, exif=exif,
                                                    dpi=(127, 127))
    answer = _judged_as_banner(client, holder.getvalue(), "zdjecie.jpg")
    assert [round(v) for v in answer["page_mm"]] == list(SHOWN_MM)
    checks = _levels(answer)
    assert checks["page_size"]["level"] == "green"
    assert checks["orientation"]["code"] == "check.orientation.exif"   # still said: a RIP may not turn it
    _assert_blank_only_at_the_top(answer, tolerance_mm=1.5)
    assert answer["measured"]["min_dpi"] == 127.0
    preview = _png_rgb(answer["preview_png"])
    assert preview.height > preview.width
    assert min(preview.getpixel((preview.width // 2, 2))) > 240       # the white strip, on top


def _rotated_banner_pdf(inherited):
    """The banner drawn landscape (240 × 140 mm) and turned upright by `/Rotate 90`: the white strip
    on the content's LEFT is the shown TOP. Live text, a low-resolution picture and a TrimBox ride
    along, so every frame the page is read in is tested at once."""
    import pikepdf
    from PIL import Image
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas as _canvas
    pt = 72 / 25.4
    buffer = io.BytesIO()
    pdf = _canvas.Canvas(buffer, pagesize=(SHOWN_MM[1] * pt, SHOWN_MM[0] * pt))
    pdf.setFillColorRGB(0.08, 0.12, 0.47)
    pdf.rect(BLANK_TOP_MM * pt, 0, (SHOWN_MM[1] - BLANK_TOP_MM) * pt, SHOWN_MM[0] * pt, fill=1, stroke=0)
    pdf.drawImage(ImageReader(Image.new("RGB", (4, 4), (230, 20, 20))), 60 * pt, 10 * pt, 60 * pt, 40 * pt)
    pdf.setFillColorRGB(1, 1, 1)
    pdf.setFont("Helvetica", 30)
    pdf.drawString(130 * pt, 70 * pt, "il il")
    pdf.showPage()
    pdf.save()
    with pikepdf.open(io.BytesIO(buffer.getvalue())) as document:
        page = document.pages[0].obj
        page.TrimBox = pikepdf.Array([20 * pt, 20 * pt, 220 * pt, 120 * pt])     # the netto, landscape
        if inherited:
            del page["/Rotate"]                       # reportlab writes /Rotate 0, which would shadow it
            document.Root.Pages.Rotate = 90
        else:
            page.Rotate = 90
        rotated = io.BytesIO()
        document.save(rotated)
    return rotated.getvalue()


@pytest.mark.parametrize("inherited", [False, True])
def test_a_page_turned_by_rotate_is_measured_the_way_it_is_shown(client, inherited):
    """pdfium already rendered the turned page; now the size, the boxes and the image rectangles
    are read in that frame too, and the overlay's rectangle lands on the picture it names."""
    answer = _judged_as_banner(client, _rotated_banner_pdf(inherited), "baner.pdf")
    assert [round(v) for v in answer["page_mm"]] == list(SHOWN_MM)
    checks = _levels(answer)
    assert checks["page_size"]["level"] == "green"
    assert checks["declared_trim"]["level"] == "green"
    assert checks["orientation"]["code"] == "check.orientation.pdf_rotate"
    _assert_blank_only_at_the_top(answer, tolerance_mm=1.0)
    # Glyph heights stay read off the file as sent: on the turned copy a glyph's box height is its
    # width, and the 30 pt "il" would measure 2.4 mm instead of 7.6.
    assert float(checks["text_height"]["values"]["smallest"]) > 5
    [region] = checks["resolution"]["regions"]
    preview = _png_rgb(answer["preview_png"])
    px_per_mm = preview.width / answer["page_mm"][0]
    red = [(x, y) for x in range(0, preview.width, 2) for y in range(0, preview.height, 2)
           if preview.getpixel((x, y))[0] > 200 and preview.getpixel((x, y))[1] < 80]
    drawn = [min(x for x, _ in red) / px_per_mm, min(y for _, y in red) / px_per_mm,
             (max(x for x, _ in red) - min(x for x, _ in red)) / px_per_mm,
             (max(y for _, y in red) - min(y for _, y in red)) / px_per_mm]
    assert all(abs(a - b) <= 2 for a, b in zip(region, drawn)), (region, drawn)


def test_an_upright_page_is_never_rewritten(client, monkeypatch):
    """`/Rotate` 0 or 360, or none: the bytes judged are the bytes sent, exactly as before."""
    import pikepdf

    def refuse(*_args, **_kwargs):
        raise AssertionError("an upright page was flattened")
    monkeypatch.setattr(identify, "upright", refuse)
    for degrees in (None, 0, 360):
        upright = _rotated_banner_pdf(inherited=False)
        with pikepdf.open(io.BytesIO(upright)) as document:
            if degrees is None:
                del document.pages[0].obj["/Rotate"]
            else:
                document.pages[0].obj.Rotate = degrees
            saved = io.BytesIO()
            document.save(saved)
        answer = _judged_as_banner(client, saved.getvalue(), "baner.pdf")
        assert [round(v) for v in answer["page_mm"]] == [SHOWN_MM[1], SHOWN_MM[0]]
        assert "orientation" not in _levels(answer)


def test_the_bar_carries_the_status_pages_controls(client, monkeypatch):
    """Guide, theme, login/logout and the menu dot — the same bar the shop's status page wears."""
    monkeypatch.setenv(app_module.SESSION_SECRET_ENV, SESSION_SECRET)
    monkeypatch.setenv(app_module.LOGIN_URL_ENV, "/status/?next={next}")
    for path in ("/plik", "/", "/szablony"):
        body = client.get(path).get_data(as_text=True)
        for marker in ('id="tourBtn"', 'id="themeToggle"', 'id="loginBtn"', 'id="logoutBtn"',
                       'id="brandDot"', 'id="brandMenu"', 'window.PREPRESS_TOUR'):
            assert marker in body, (path, marker)
        assert 'const GATED = true;' in body
        assert '"/status/?next={next}"' in body


def test_the_hero_pictures_are_the_shops_and_optional(client, monkeypatch, tmp_path):
    """A bare install has no pictures; a configured directory serves only the named slots."""
    assert client.get("/hero/whole").status_code == 404
    assert "/hero/" not in client.get("/plik").get_data(as_text=True)
    (tmp_path / "hero.webp").write_bytes(b"RIFF")
    monkeypatch.setenv(app_module.HERO_DIR_ENV, str(tmp_path))
    assert client.get("/hero/whole").data == b"RIFF"
    assert client.get("/hero/left").status_code == 404
    assert client.get("/hero/..%2Fhero").status_code == 404
    assert "/hero/whole?v=" in client.get("/plik").get_data(as_text=True)


def test_the_shops_guide_is_linked_only_when_configured(client, monkeypatch):
    """The guide is the shop's document, so a bare install links nothing."""
    guide = "/status/jak-przygotowac-plik.pdf"
    for path in ("/plik", "/", "/szablony"):
        assert guide not in client.get(path).get_data(as_text=True), path
    monkeypatch.setenv(app_module.GUIDE_URL_ENV, guide)
    for path in ("/plik", "/", "/szablony"):
        assert f'href="{guide}"' in client.get(path).get_data(as_text=True), path


def test_the_pages_stay_reachable_behind_the_gate(client, monkeypatch):
    """A visitor who followed a link meets the page and is told to log in — not a bare 401."""
    monkeypatch.setenv(app_module.SESSION_SECRET_ENV, SESSION_SECRET)
    assert client.get("/plik").status_code == 200
    assert client.get("/szablony").status_code == 200


def test_the_landing_page_is_the_checker_and_asks_for_a_login_only_with_a_file(client, monkeypatch):
    monkeypatch.setenv(app_module.SESSION_SECRET_ENV, SESSION_SECRET)
    landing = client.get("/").get_data(as_text=True)
    assert 'id="drop"' in landing and 'id="loginPrompt"' in landing
    assert "setTimeout(goToLogin" not in landing


# ── Mounted under a path ────────────────────────────────────────────────────

def test_a_mounted_page_prefixes_its_own_links(client):
    """Behind a proxy the app is not at the root, and every link it writes has to say so or it
    walks out of the mount and hits whatever else lives on that host."""
    body = client.get("/plik", headers={"X-Forwarded-Prefix": "/sprawdz"}).get_data(as_text=True)
    # Every API call on the page is built from this one constant, so the prefix has to land here…
    assert 'const BASE = "/sprawdz";' in body
    # …and nowhere may a call bypass it with a root-relative literal.
    assert '"/api/check"' not in body and "'/api/check'" not in body
    assert "fetch('/api" not in body and 'fetch("/api' not in body


def test_unmounted_pages_carry_no_prefix(client):
    body = client.get("/plik").get_data(as_text=True)
    assert "/api/check" in body and "//api/check" not in body


# ── The customer surface needs no login ─────────────────────────────────────

def test_the_generator_page_and_material_list_are_open(client):
    assert client.get("/szablony").status_code == 200
    body = client.get("/api/materials").get_json()
    assert body["materials"][0]["id"] == "banner-frontlit-510"
    # The rules are public on purpose: a customer choosing a material should see what it demands.
    assert body["materials"][0]["bleed_mm"] == 20


def test_resolve_reports_the_boxes_before_anything_is_downloaded(client):
    answer = client.post("/api/resolve", json={"material": "banner-frontlit-510",
                                               "width": "100", "height": "300", "unit": "cm"})
    resolved = answer.get_json()["item"]
    assert resolved["netto_mm"] == [1000, 3000]
    assert resolved["brutto_mm"] == [1040, 3040]
    assert resolved["safe_mm_box"] == [940, 2940]


@pytest.mark.parametrize("payload, code", [
    ({"material": "nope", "width": "1", "height": "1", "unit": "m"}, "unknown_material"),
    ({"material": "banner-frontlit-510", "width": "", "height": "300", "unit": "cm"},
     "dimensions_required"),
    ({"material": "banner-frontlit-510", "width": "abc", "height": "3", "unit": "m"},
     "not_a_number"),
    ({"material": "banner-frontlit-510", "width": "3000", "height": "2000", "unit": "cm"},
     "too_big_to_panel"),
])
def test_bad_input_is_refused_with_a_CODE_so_the_shop_owns_the_wording(client, payload, code):
    answer = client.post("/api/resolve", json=payload)
    assert answer.status_code == 400
    body = answer.get_json()
    assert body["code"] == code
    assert body["error"], "a code with no rendered text would leave the UI blank"


def test_the_queue_downloads_one_pdf_with_a_page_per_item(client):
    answer = client.post("/api/template", json={"items": [
        {"material": "banner-frontlit-510", "width": "100", "height": "300", "unit": "cm",
         "label": "Baner A"},
        {"material": "banner-frontlit-510", "width": "60", "height": "200", "unit": "cm"},
    ]})
    assert answer.status_code == 200
    assert answer.mimetype == "application/pdf"
    pdf_bytes = answer.data
    # Every page must identify itself, which is the point of the whole design.
    first = identify.read_stamp(pdf_bytes, 0)
    second = identify.read_stamp(pdf_bytes, 1)
    assert first and second
    assert first["stamp"]["netto_mm"] == [1000, 3000]
    assert first["stamp"]["label"] == "Baner A"
    assert second["stamp"]["netto_mm"] == [600, 2000]


def test_an_empty_or_oversized_queue_is_refused(client):
    assert client.post("/api/template", json={"items": []}).status_code == 400
    too_many = [{"material": "banner-frontlit-510", "width": "10", "height": "10", "unit": "cm"}] * 60
    answer = client.post("/api/template", json={"items": too_many})
    assert answer.status_code == 400
    assert "At most" in answer.get_json()["error"]


# ── The round trip through the HTTP surface ─────────────────────────────────

def test_a_generated_template_comes_back_recognised(client):
    generated = client.post("/api/template", json={"items": [
        {"material": "banner-frontlit-510", "width": "100", "height": "300", "unit": "cm"}]}).data

    answer = client.post("/api/check", data={"file": (io.BytesIO(generated), "returned.pdf")},
                         content_type="multipart/form-data")
    body = answer.get_json()
    assert body["recognised"] is True
    assert body["expected"]["netto_mm"] == [1000, 3000]
    assert body["material"]["id"] == "banner-frontlit-510"
    # The unchanged template comes back as exactly what it is: the bare template — recognised,
    # with nothing to judge yet.
    assert body["bare_template"] is True
    assert body["checks"] == []


def test_a_foreign_file_is_reported_as_unrecognised_not_guessed_at(client):
    answer = client.post("/api/check",
                         data={"file": (io.BytesIO(b"%PDF-1.7\nnot ours"), "x.pdf")},
                         content_type="multipart/form-data")
    body = answer.get_json()
    assert body["recognised"] is False
    assert body["reason"]


def test_check_without_a_file_is_a_400(client):
    assert client.post("/api/check", data={}, content_type="multipart/form-data").status_code == 400


def test_a_returned_blank_template_is_caught_not_passed(client):
    """Sending our own empty template back must never read as a pass. It comes back recognised as
    the BARE template — guides still in, no artwork — and the summary says design-first, never the
    OK line a blank file could ride into production on."""
    generated = client.post("/api/template", json={"items": [
        {"material": "banner-frontlit-510", "width": "100", "height": "300", "unit": "cm"}]}).data
    body = client.post("/api/check", data={"file": (io.BytesIO(generated), "r.pdf")},
                       content_type="multipart/form-data").get_json()
    assert body["bare_template"] is True
    assert body["measured"]["guides_present"] is True
    assert "szablon" in body["summary"].lower()
    assert not body["summary"].lower().startswith("ok")


def _banner_template(client, scale):
    return client.post("/api/template", json={"items": [
        {"material": "banner-frontlit-510", "width": "1000", "height": "500",
         "scale": scale}]}).data


# The same banner judged by material and size instead of by its stamp. That road always expects
# 1:1, so at 1:10 only the scale the file was MEASURED at (`measured_at` in `_judge`) is 10 — the
# road that tells a fix reading that scale from one reading the stamped one.
BY_MATERIAL = {"material": "banner-frontlit-510", "width": "1000", "height": "500"}


@pytest.mark.parametrize("road", ["stamp", "material"])
@pytest.mark.parametrize("scale", [1, 10])
def test_a_bare_template_is_recognised_at_any_scale(client, scale, road):
    """A 1:10 template sent straight back read as artwork 52 mm short of the bleed, with no guides:
    its blank edges were page millimetres divided by a full-size brutto, and the paper looked for
    either side of its 2 mm netto line reached our own brutto line at the page edge (2026-09-30)."""
    form = {"file": (io.BytesIO(_banner_template(client, scale)), "szablon.pdf"),
            **(BY_MATERIAL if road == "material" else {})}
    body = client.post("/api/check", data=form, content_type="multipart/form-data").get_json()
    assert body["expected"]["scale"] == (scale if road == "stamp" else 1)
    assert body["measured"]["guides_present"] is True
    assert body["bare_template"] is True, body["summary"]
    assert body["checks"] == []
    assert body["summary"] == messages.render("summary.bare_template")


@pytest.mark.parametrize("road", ["stamp", "material"])
@pytest.mark.parametrize("scale", [1, 10])
def test_a_bleed_shortfall_is_weighed_and_said_at_full_size(client, scale, road):
    """Artwork stopping 15 mm short of the left edge — 1.5 page-mm at 1:10. Over half the 20 mm
    bleed, so RED at every scale, and the customer reads the 15 mm the banner will show. In page
    millimetres the 1:10 file weighed 1.5 against the full-size bleed: amber, "brakuje 1.5 mm"."""
    pdf = _painted_over(_banner_template(client, scale), left_mm=15 / scale)
    form = {"file": (io.BytesIO(pdf), "projekt.pdf"), **(BY_MATERIAL if road == "material" else {})}
    body = client.post("/api/check", data=form, content_type="multipart/form-data").get_json()
    assert body["expected"]["scale"] == (scale if road == "stamp" else 1)
    assert body["bare_template"] is False
    assert body["measured"]["blank_edges_mm"][0] == pytest.approx(15.0)
    bleed = next(c for c in body["checks"] if c["id"] == "bleed_coverage")
    assert bleed["level"] == "red"
    assert bleed["values"] == {"missing": "15.0", "bleed": "20"}
    assert "brakuje 15.0 mm" in bleed["title"]


def _with_trimbox(pdf_bytes, width_mm, height_mm):
    """The file with a TrimBox of this many PAGE millimetres declared, centred on the page."""
    import pikepdf

    source = pikepdf.open(io.BytesIO(pdf_bytes))
    page = source.pages[0]
    page_w, page_h = float(page.mediabox[2]), float(page.mediabox[3])
    w, h = width_mm * 72 / 25.4, height_mm * 72 / 25.4
    page.obj[pikepdf.Name("/TrimBox")] = pikepdf.Array(
        [(page_w - w) / 2, (page_h - h) / 2, (page_w + w) / 2, (page_h + h) / 2])
    out = io.BytesIO()
    source.save(out)
    return out.getvalue()


@pytest.mark.parametrize("road", ["stamp", "material"])
@pytest.mark.parametrize("scale", [1, 10])
def test_a_declared_trimbox_is_judged_at_the_scale_the_page_is_drawn(client, scale, road):
    """A TrimBox on the finished size is right at any scale and is said at full size; one 10 %
    narrow is wrong at any scale. The material road expects 1:1 and divided by that, so every
    correct 1:10 TrimBox read red, and the stamped road told a 1000 x 500 banner its finished
    size was 100×50 mm (2026-09-30)."""
    design = _painted_over(_banner_template(client, scale))

    def declared_trim(width_mm, height_mm):
        pdf = _with_trimbox(design, width_mm / scale, height_mm / scale)
        form = {"file": (io.BytesIO(pdf), "projekt.pdf"),
                **(BY_MATERIAL if road == "material" else {})}
        body = client.post("/api/check", data=form, content_type="multipart/form-data").get_json()
        assert body["expected"]["scale"] == (scale if road == "stamp" else 1)
        return next(c for c in body["checks"] if c["id"] == "declared_trim")

    right = declared_trim(1000, 500)
    assert right["level"] == "green", right["title"]
    assert right["values"] == {"trim_w": "1000", "trim_h": "500",
                               "expected_w": "1000", "expected_h": "500"}
    assert "1000×500 mm" in right["title"]
    assert declared_trim(900, 500)["level"] == "red"


CUT_BANNER = dict(BANNER, id="baner-ciety", name="Baner cięty", cut_path=True)


@pytest.mark.parametrize("road", ["stamp", "material"])
@pytest.mark.parametrize("scale", [1, 10])
def test_the_knife_is_measured_and_weighed_at_full_size(client, scale, road):
    """25 mm of artwork beyond the knife is a good cut file at any scale; 5 mm is too little
    against a 20 mm bleed, and the customer reads 5 mm. The die margins ignored the scale: at 1:10
    the good file read as too tight ("z lewej 2.5 mm") and the tight one said 0.5 mm; the die
    itself read 99×49 mm with 296 mm of cutting for a 990 x 490 mm knife (2026-09-30)."""
    client.post("/api/admin/materials", headers={"X-Admin-Token": TOKEN},
                json={"material": CUT_BANNER})
    template = client.post("/api/template", json={"items": [
        {"material": CUT_BANNER["id"], "width": "1000", "height": "500", "scale": scale}]}).data
    by_material = {"material": CUT_BANNER["id"], "width": "1000", "height": "500"}

    def knife(gap_mm):
        pdf = _painted_over(template, die_gap_mm=gap_mm / scale)
        form = {"file": (io.BytesIO(pdf), "wykrojnik.pdf"),
                **(by_material if road == "material" else {})}
        body = client.post("/api/check", data=form, content_type="multipart/form-data").get_json()
        assert body["expected"]["scale"] == (scale if road == "stamp" else 1)
        assert body["die"]["contours"] == 1
        return {c["id"]: c for c in body["checks"] if c["id"] in ("cut_margins", "cut_geometry")}

    good = knife(25)
    assert good["cut_margins"]["level"] == "green", good["cut_margins"]["title"]
    # The 1040 x 540 mm page less 25 mm a side: a 990 x 490 mm die, 2.96 m of knife travel.
    geometry = good["cut_geometry"]
    assert (geometry["values"]["cut_w"], geometry["values"]["cut_h"]) == ("990", "490")
    assert geometry["values"]["length"] == "2.96 m"
    assert "990×490 mm" in geometry["title"]
    tight = knife(5)["cut_margins"]
    assert tight["code"] == "check.cut_margins.tight"
    assert tight["values"]["sides"] == ("z lewej 5.0 mm, u góry 5.0 mm, "
                                        "z prawej 5.0 mm, u dołu 5.0 mm")


CUT_BOARD = dict(BANNER, id="plansza-cieta", name="Plansza cięta", bleed_mm=5, safe_mm=10,
                 cut_path=True)


@pytest.mark.parametrize("road", ["stamp", "material"])
@pytest.mark.parametrize("scale", [1, 10])
def test_a_knife_one_small_bleed_from_the_edge_is_measured_at_any_scale(client, scale, road):
    """The correctly prepared cut file: its knife a 5 mm bleed from the page edge — half a
    page-millimetre at 1:10. The sample outside the knife landed past the edge there, and the file
    came back "Nie zmierzyliśmy grafiki wokół wykrojnika" (2026-09-30)."""
    client.post("/api/admin/materials", headers={"X-Admin-Token": TOKEN},
                json={"material": CUT_BOARD})
    template = client.post("/api/template", json={"items": [
        {"material": CUT_BOARD["id"], "width": "1000", "height": "500", "scale": scale}]}).data
    form = {"file": (io.BytesIO(_painted_over(template, die_gap_mm=5 / scale)), "plansza.pdf"),
            **({"material": CUT_BOARD["id"], "width": "1000", "height": "500"}
               if road == "material" else {})}
    body = client.post("/api/check", data=form, content_type="multipart/form-data").get_json()
    assert body["expected"]["scale"] == (scale if road == "stamp" else 1)
    margins = next(c for c in body["checks"] if c["id"] == "cut_margins")
    assert margins["code"] == "check.cut_margins.ok", margins["title"]


# ── The admin surface is gated ──────────────────────────────────────────────

def test_admin_writes_are_refused_without_the_token(client):
    answer = client.post("/api/admin/materials", json={"material": BANNER})
    assert answer.status_code == 403
    assert client.delete("/api/admin/materials/banner-frontlit-510").status_code == 403


def test_admin_writes_are_refused_with_the_wrong_token(client):
    answer = client.post("/api/admin/materials", json={"material": BANNER},
                         headers={"X-Admin-Token": "wrong"})
    assert answer.status_code == 403


def test_a_json_body_that_is_not_an_object_is_refused_not_crashed(client):
    assert client.post("/api/admin/materials", json=["token"]).status_code == 403


@pytest.mark.parametrize("scale", ["abc", 0.5, -2])
def test_a_scale_that_is_not_a_whole_number_is_an_error_the_customer_reads(client, scale):
    answer = client.post("/api/template", json={"items": [
        {"material": BANNER["id"], "width": "1000", "height": "500", "scale": scale}]})
    assert 400 <= answer.status_code < 500


def test_a_forwarded_prefix_that_is_not_a_path_is_ignored(client):
    hostile = '/x";alert(1);//'
    body = client.get("/plik", headers={"X-Forwarded-Prefix": hostile}).get_data(as_text=True)
    assert "alert(1)" not in body
    assert 'const BASE = "";' in body


def test_the_panel_is_DISABLED_when_no_token_is_configured(client, monkeypatch):
    """Fail closed. An unauthenticated panel that edits print rules must not be the fallback."""
    monkeypatch.delenv(app_module.ADMIN_TOKEN_ENV, raising=False)
    answer = client.post("/api/admin/materials", json={"material": BANNER},
                         headers={"X-Admin-Token": "anything"})
    assert answer.status_code == 503
    assert "disabled" in answer.get_json()["error"]
    # And the page says so rather than showing a form that cannot work.
    assert b"Panel wy" in client.get("/admin").data


def test_the_admin_page_groups_the_severity_controls_under_four_headings(client):
    page = client.get("/admin").get_data(as_text=True)
    for heading in ("Rozmiar i spad", "Kolor", "Plik PDF", "Nazwa i format"):
        assert f"title: '{heading}'" in page
    assert "dotyczy też plików TIFF, JPG i PNG" in page


def test_the_admin_page_loads_the_rule_level_script(client):
    page = client.get("/admin").get_data(as_text=True)
    assert "rule-levels.js" in page
    assert client.get("/static/rule-levels.js").status_code == 200


def test_an_admin_can_add_edit_and_remove_a_material(client):
    headers = {"X-Admin-Token": TOKEN}
    added = client.post("/api/admin/materials", headers=headers, json={"material": {
        "id": "folia-solwent", "name": "Folia solwentowa", "bleed_mm": 3, "safe_mm": 3,
        "min_dpi": 300, "colour": "cmyk"}})
    assert added.status_code == 200
    assert len(added.get_json()["materials"]) == 2

    edited = client.post("/api/admin/materials", headers=headers, json={"material": {
        "id": "folia-solwent", "name": "Folia solwentowa PREMIUM", "bleed_mm": 5, "safe_mm": 4,
        "colour": "cmyk"}})
    assert edited.get_json()["material"]["bleed_mm"] == 5
    assert len(edited.get_json()["materials"]) == 2, "editing duplicated the material"

    removed = client.delete("/api/admin/materials/folia-solwent", headers=headers)
    assert [m["id"] for m in removed.get_json()["materials"]] == ["banner-frontlit-510"]
    assert client.delete("/api/admin/materials/folia-solwent", headers=headers).status_code == 404


def test_an_invalid_material_is_refused_with_the_reason(client):
    answer = client.post("/api/admin/materials", headers={"X-Admin-Token": TOKEN},
                         json={"material": {"id": "Bad Id", "name": "x", "bleed_mm": 3,
                                            "safe_mm": 3}})
    assert answer.status_code == 400
    assert "Id must be" in answer.get_json()["error"]


def test_an_admin_edit_is_visible_to_the_customer_surface_immediately(client):
    """No restart: the store reloads on mtime, which is the reason rules live in a file."""
    client.post("/api/admin/materials", headers={"X-Admin-Token": TOKEN}, json={"material": dict(
        BANNER, bleed_mm=35)})
    resolved = client.post("/api/resolve", json={"material": "banner-frontlit-510",
                                                 "width": "100", "height": "100",
                                                 "unit": "cm"}).get_json()["item"]
    assert resolved["brutto_mm"] == [1070, 1070]


def test_health_reports_whether_the_admin_panel_is_usable(client):
    body = client.get("/health").get_json()
    assert body["ok"] is True and body["materials"] == 1 and body["admin_configured"] is True


# ── The shop edits its own customer-facing text ──────────────────────────────

def test_an_admin_can_read_and_replace_the_customer_messages(client):
    headers = {"X-Admin-Token": TOKEN}
    listed = client.get("/api/admin/messages", headers=headers).get_json()
    assert "panelled" in listed["defaults"]
    assert "panelled" in listed["info_codes"], "panelling is advice, not an error"
    assert listed["overrides"] == {}

    saved = client.post("/api/admin/messages", headers=headers, json={
        "messages": {"panelled": "Drukujemy w {panels} brytach i zgrzewamy."}})
    assert saved.get_json()["overrides"]["panelled"].startswith("Drukujemy")


def test_the_customer_sees_the_shop_wording_not_ours(client):
    """The whole point of the message layer."""
    client.post("/api/admin/messages", headers={"X-Admin-Token": TOKEN}, json={
        "messages": {"panelled": "SKLEP: {panels} bryty."}})
    # 4 x 4 m on a 1600 mm roll: neither way round fits, so it is panelled.
    answer = client.post("/api/resolve", json={"material": "banner-frontlit-510",
                                               "width": "400", "height": "400", "unit": "cm"})
    notices = answer.get_json()["notices"]
    assert [n["code"] for n in notices] == ["panelled"]
    assert notices[0]["text"].startswith("SKLEP:")
    assert notices[0]["level"] == "info"


def test_editing_messages_does_not_wipe_the_materials_and_vice_versa(client):
    """Both live in one file, so each save must preserve the other half."""
    headers = {"X-Admin-Token": TOKEN}
    client.post("/api/admin/messages", headers=headers, json={"messages": {"panelled": "keep me"}})
    client.post("/api/admin/materials", headers=headers, json={"material": dict(BANNER, safe_mm=44)})

    assert client.get("/api/admin/messages", headers=headers).get_json()["overrides"] == {
        "panelled": "keep me"}
    assert client.get("/api/materials").get_json()["materials"][0]["safe_mm"] == 44


def test_fitting_the_roll_one_way_says_nothing_through_the_api(client):
    """1.8 x 1.0 m on a 1.6 m roll: rotated it fits, and the customer hears nothing about it."""
    answer = client.post("/api/resolve", json={"material": "banner-frontlit-510",
                                               "width": "180", "height": "100", "unit": "cm"})
    body = answer.get_json()
    assert body["notices"] == []
    assert body["item"]["panels"] == 1


def test_messages_are_admin_only(client):
    assert client.get("/api/admin/messages").status_code == 403
    assert client.post("/api/admin/messages", json={"messages": {}}).status_code == 403


# ── The shop sets how serious each rule is ───────────────────────────────────

def test_an_admin_can_read_the_rules_with_the_wording_each_one_uses(client):
    """The panel labels a severity control with the sentence the customer would get, so there is no
    second list of human names to drift out of date."""
    listed = client.get("/api/admin/rules", headers={"X-Admin-Token": TOKEN}).get_json()
    assert "colour_mode" in listed["rule_ids"]
    assert "off" in listed["levels"]
    assert "RGB" in listed["labels"]["colour_mode"]
    assert listed["overrides"] == {}
    assert listed["groups"]["colour_mode"] == "colour"
    assert set(listed["groups"]) == set(listed["rule_ids"])


def test_a_reworded_rule_relabels_its_own_control(client):
    headers = {"X-Admin-Token": TOKEN}
    client.post("/api/admin/messages", headers=headers,
                json={"messages": {"check.colour_mode.rgb": "Plik jest w RGB, poprawimy."}})
    listed = client.get("/api/admin/rules", headers=headers).get_json()
    assert listed["labels"]["colour_mode"] == "Plik jest w RGB, poprawimy."


def test_severities_round_trip_and_an_unknown_level_is_dropped(client):
    headers = {"X-Admin-Token": TOKEN}
    saved = client.post("/api/admin/rules", headers=headers,
                        json={"rules": {"fonts": "off", "colour_mode": "chartreuse"}})
    assert saved.get_json()["overrides"] == {"fonts": "off"}
    assert client.get("/api/admin/rules",
                      headers=headers).get_json()["overrides"] == {"fonts": "off"}


def _painted_over(template_pdf, left_mm=0.0, die_gap_mm=None):
    """The template with a full-page rectangle of "artwork" inked over it — so the checker sees a
    design (not the bare template) while the template's own fonts and stamp stay in the file.
    `left_mm` of PAGE is left unpainted on the left, for artwork that stops short of the edge;
    `die_gap_mm` strokes a knife in a `Cut` separation that far in from every page edge."""
    import pikepdf
    from reportlab.lib.colors import CMYKColorSep
    from reportlab.pdfgen import canvas as rl_canvas

    source = pikepdf.open(io.BytesIO(template_pdf))
    page = source.pages[0]
    width, height = float(page.mediabox[2]), float(page.mediabox[3])
    ink = io.BytesIO()
    painter = rl_canvas.Canvas(ink, pagesize=(width, height))
    painter.setFillColorRGB(0.2, 0.4, 0.8)
    left = left_mm * 72 / 25.4
    painter.rect(left, 0, width - left, height, fill=1, stroke=0)
    if die_gap_mm is not None:
        gap = die_gap_mm * 72 / 25.4
        painter.setStrokeColor(CMYKColorSep(0, 1, 0, 0, spotName="Cut"))
        painter.setLineWidth(0.5)
        painter.rect(gap, gap, width - 2 * gap, height - 2 * gap, stroke=1, fill=0)
    painter.save()
    overlay = pikepdf.open(ink)                  # kept alive: add_overlay borrows the page
    page.add_overlay(overlay.pages[0])
    out = io.BytesIO()
    source.save(out)
    return out.getvalue()


def test_a_silenced_rule_stops_appearing_in_a_real_check(client):
    """End to end: a designed-on template genuinely trips the font rule, and the shop turns it
    off. Painted over first — a BARE template short-circuits to no findings at all."""
    pdf = _painted_over(client.post("/api/template", json={"items": [
        {"material": "banner-frontlit-510", "width": "100", "height": "200", "unit": "cm"}]}).data)

    def font_findings():
        answer = client.post("/api/check", data={"file": (io.BytesIO(pdf), "szablon.pdf")},
                             content_type="multipart/form-data").get_json()
        return [c for c in answer["checks"] if c["id"] == "fonts"]

    assert font_findings()[0]["level"] == "amber"
    client.post("/api/admin/rules", headers={"X-Admin-Token": TOKEN},
                json={"rules": {"fonts": "off"}})
    assert font_findings() == []


def test_a_materials_own_level_changes_a_real_check_and_a_bad_payload_is_a_400(client):
    headers = {"X-Admin-Token": TOKEN}
    pdf = _painted_over(client.post("/api/template", json={"items": [
        {"material": "banner-frontlit-510", "width": "100", "height": "200", "unit": "cm"}]}).data)

    def font_level():
        answer = client.post("/api/check", data={"file": (io.BytesIO(pdf), "szablon.pdf")},
                             content_type="multipart/form-data").get_json()
        return [c["level"] for c in answer["checks"] if c["id"] == "fonts"]

    assert font_level() == ["amber"]
    saved = client.post("/api/admin/materials", headers=headers,
                        json={"material": dict(BANNER, rule_levels={"fonts": "red"})})
    assert saved.status_code == 200 and saved.get_json()["material"]["rule_levels"] == {"fonts": "red"}
    assert font_level() == ["red"]
    # The shop silencing the rule does not overrule the material's own choice.
    client.post("/api/admin/rules", headers=headers, json={"rules": {"fonts": "off"}})
    assert font_level() == ["red"]
    bad = client.post("/api/admin/materials", headers=headers,
                      json={"material": dict(BANNER, rule_levels="red")})
    assert bad.status_code == 400


def test_finished_size_is_the_price_list_size_not_the_hem():
    """The caption under a Vento template must read what the price list sells (S Play = 60×220,
    Regular S = 75×220): page − 200 mm. A non-Vento template keeps its cut outline."""
    from prepress.app import _finished_mm

    vento = {"name": "Flaga S Play A jednostronna", "page_mm": [800.76, 2400.76],
             "trim_mm": [722.91, 2320.33]}
    regular = {"name": "Flaga Vento Regular S", "page_mm": [950.35, 2400.35],
               "trim_mm": [890.0, 2340.0]}
    banner = {"name": "Stadion Miejski", "page_mm": [1006.0, 3006.0], "trim_mm": [1000.0, 3000.0]}
    assert [round(v / 10) for v in _finished_mm(vento)] == [60, 220]
    assert [round(v / 10) for v in _finished_mm(regular)] == [75, 220]
    assert _finished_mm(banner) == [1000.0, 3000.0]
    assert _finished_mm({"name": "Flaga S Play A"}) is None


def test_a_file_rebuilt_by_a_design_app_is_recognised_by_its_printed_token(client):
    """Illustrator/Affinity exports rebuild the PDF: the page-dictionary stamp dies, the drawn
    content survives. Stripping the stamp key simulates that export — the checker must still
    recognise the file from the printed `prepress-open:<token>` line in the bleed corner.
    Printed identity is a STORED-template feature (quick-generator sheets have no token), so the
    test stores one first."""
    import pikepdf

    from prepress import from_template, materials
    from prepress.generate import STAMP_KEY

    template = {"token": "PrintedT1", "name": "Baner testowy 100x300",
                "page_mm": [1006.0, 3006.0], "trim_mm": [1000.0, 3000.0],
                "bleed_mm": 3.0, "safe_mm": 30.0, "sides": 1,
                "material": "banner-frontlit-510", "source_name": "t.pdf", "note": "",
                "outlines": [{"closed": True, "width_mm": 1000, "height_mm": 3000,
                              "origin_mm": [3, 3], "start": [3, 3],
                              "segments": [["l", 1003, 3], ["l", 1003, 3003], ["l", 3, 3003]],
                              "type": "cut", "safe_base": False}]}
    materials.upsert_template(template)
    generated = from_template.build_pdf(materials.get_template("PrintedT1"))

    stripped = pikepdf.open(io.BytesIO(generated))
    for page in stripped.pages:
        del page.obj[pikepdf.Name(STAMP_KEY)]
    out = io.BytesIO()
    stripped.save(out)

    body = client.post("/api/check", data={"file": (io.BytesIO(out.getvalue()), "eksport.pdf")},
                       content_type="multipart/form-data").get_json()
    assert body["recognised"] is True, body
    assert body["bare_template"] is True            # still the bare template, just re-exported
    assert not body.get("assumed_template")         # printed identity is exact, not a human guess


def test_a_later_page_is_judged_by_its_own_outlines_and_boxes(client):
    """Our bare sheet on page 1, the design on page 2 with a TrimBox 100 mm narrow. Checking page
    2 read page 1's vectors and page 1's boxes: the design was told our guides were still in it,
    and its own wrong TrimBox went unread (2026-09-30)."""
    import pikepdf
    from reportlab.pdfgen import canvas as rl_canvas

    from prepress import from_template
    from prepress.generate import STAMP_KEY

    materials.upsert_template({
        "token": "PagesT1", "name": "Baner testowy 100x300", "page_mm": [1006.0, 3006.0],
        "trim_mm": [1000.0, 3000.0], "bleed_mm": 3.0, "safe_mm": 30.0, "sides": 1,
        "material": "banner-frontlit-510", "source_name": "t.pdf", "note": "",
        "outlines": [{"closed": True, "width_mm": 1000, "height_mm": 3000,
                      "origin_mm": [3, 3], "start": [3, 3],
                      "segments": [["l", 1003, 3], ["l", 1003, 3003], ["l", 3, 3003]],
                      "type": "cut", "safe_base": False}]})
    sheet = pikepdf.open(io.BytesIO(from_template.build_pdf(materials.get_template("PagesT1"))))
    width, height = (float(v) for v in sheet.pages[0].mediabox[2:])
    ink = io.BytesIO()
    painter = rl_canvas.Canvas(ink, pagesize=(width, height))
    painter.setFillColorRGB(0.2, 0.4, 0.8)
    painter.rect(0, 0, width, height, fill=1, stroke=0)
    painter.save()
    design = pikepdf.open(ink)                   # kept open until the save: the page is borrowed
    sheet.pages.append(design.pages[0])
    second = sheet.pages[1]
    second.obj[pikepdf.Name(STAMP_KEY)] = sheet.pages[0].obj[pikepdf.Name(STAMP_KEY)]
    narrow, bleed = 900 * 72 / 25.4, 3 * 72 / 25.4
    second.obj[pikepdf.Name("/TrimBox")] = pikepdf.Array(
        [(width - narrow) / 2, bleed, (width + narrow) / 2, height - bleed])
    two_pages = io.BytesIO()
    sheet.save(two_pages)

    def page(index):
        return client.post("/api/check", data={"file": (io.BytesIO(two_pages.getvalue()), "dwie.pdf"),
                                               "page": str(index)},
                           content_type="multipart/form-data").get_json()

    bare, designed = page(0), page(1)
    assert bare["bare_template"] is True and bare["measured"]["guides_present"] is True
    assert designed["measured"]["guides_present"] is False
    checks = {c["id"]: c for c in designed["checks"]}
    assert checks["template_guides"]["level"] == "green"
    assert checks["declared_trim"]["level"] == "red"
    assert designed["declared_boxes_mm"]["trimbox"][0] == pytest.approx(900, abs=0.1)


def test_the_back_of_a_pair_is_not_asked_for_a_wykrojnik(client):
    """The die line travels with the FRONT file of a two-file pair: the same painted file on the
    same cut-work material trips cut_path on a plain check, and saying side=back silences exactly
    that finding — nothing else."""
    cut_material = dict(BANNER, id="flaga-poliester", name="Flaga poliester", cut_path=True)
    client.post("/api/admin/materials", headers={"X-Admin-Token": TOKEN},
                json={"material": cut_material})
    pdf = _painted_over(client.post("/api/template", json={"items": [
        {"material": "flaga-poliester", "width": "100", "height": "200", "unit": "cm"}]}).data)

    def check_ids(**extra):
        body = client.post("/api/check",
                           data={"file": (io.BytesIO(pdf), "strona.pdf"), **extra},
                           content_type="multipart/form-data").get_json()
        return [c["id"] for c in body["checks"]]

    plain, back = check_ids(), check_ids(side="back")
    assert "cut_path" in plain
    assert "cut_path" not in back
    assert sorted(back) == sorted(c for c in plain if c != "cut_path")


def test_rule_severities_are_admin_only(client):
    assert client.get("/api/admin/rules").status_code == 403
    assert client.post("/api/admin/rules", json={"rules": {}}).status_code == 403


def test_access_log_names_the_caller_and_the_request(client, caplog):
    """One INFO line per request — who, from where, what, status, time — or the console stays blank."""
    import logging
    with caplog.at_level(logging.INFO, logger="prepress.app"):
        client.get("/health", headers={"X-Forwarded-For": "203.0.113.9, 10.0.0.1"})
    lines = [r.getMessage() for r in caplog.records if " GET /health " in r.getMessage()]
    assert lines and lines[0].startswith("203.0.113.9 ") and " 200 " in lines[0]


def test_a_session_cookie_identifies_a_navigation_like_a_bearer_does(client, monkeypatch, caplog):
    """Links carry no Authorization header; the bar mirrors the token into a cookie of the same
    name, and the server reads either — so a template download is logged under the NIP."""
    import logging
    import jwt
    monkeypatch.setenv("PREPRESS_SESSION_SECRET", "s3cret")
    monkeypatch.setenv("PREPRESS_SESSION_STORAGE_KEY", "status_token")
    token = jwt.encode({"nip": "5261234567"}, "s3cret", algorithm="HS256")
    client.set_cookie("status_token", token)
    with caplog.at_level(logging.INFO, logger="prepress.app"):
        client.get("/health")
    assert any(" 5261234567 GET /health " in r.getMessage() for r in caplog.records)


def test_the_admin_page_hides_its_token_field_behind_a_proxy_that_holds_it(client, monkeypatch):
    monkeypatch.setenv("PREPRESS_ADMIN_TOKEN", "t")
    plain = client.get("/admin").get_data(as_text=True)
    assert "const PROXIED = false" in plain and 'aria-label="Token panelu">' in plain
    proxied = client.get("/admin", headers={"X-Admin-Token": "t"}).get_data(as_text=True)
    assert "const PROXIED = true" in proxied and 'aria-label="Token panelu" hidden>' in proxied


# ── The print scene: a banner, a mesh or a board at the ordered size ────────

def _scene_cfg(page):
    """The `initial` config the scene page embeds."""
    line = next(row for row in page.splitlines() if row.strip().startswith("const initial ="))
    return json.loads(line.split("=", 1)[1].strip().rstrip(";"))


def test_the_print_scene_carries_the_ordered_size(client):
    answer = client.get("/scena/baner?w=7000&h=1000&oczka=300&label=TEST")
    assert answer.status_code == 200
    cfg = _scene_cfg(answer.get_data(as_text=True))
    assert cfg == {"kind": "baner", "title": "Baner", "w": 7000.0, "h": 1000.0, "t": 5.0, "sides": 1,
                   "oczka": 300.0, "label": "TEST"}


def test_a_board_scene_takes_its_thickness_and_sides(client):
    cfg = _scene_cfg(client.get("/scena/plyta?w=1200&h=800&t=10&sides=2").get_data(as_text=True))
    assert (cfg["kind"], cfg["t"], cfg["sides"]) == ("plyta", 10.0, 2)


def test_scene_sizes_are_clamped_and_garbage_falls_back(client):
    cfg = _scene_cfg(client.get("/scena/siatka?w=999999&h=1&t=abc&oczka=nan").get_data(as_text=True))
    assert (cfg["w"], cfg["h"], cfg["t"], cfg["oczka"]) == (20000.0, 100.0, 5.0, 500)


def test_an_unknown_scene_is_a_404(client):
    assert client.get("/scena/rakieta").status_code == 404


def test_the_three_scenes_share_one_shot_frame_helper():
    """The `?shot=1` maths lives in static/shot-frame.js once: a page with its own copy drifts (the GLB viewer's
    measured its bounds before the turn)."""
    templates = os.path.join(os.path.dirname(app_module.__file__), "templates")
    for name in ("model3d.html", "model3d_glb.html", "scene.html"):
        with open(os.path.join(templates, name), encoding="utf-8") as handle:
            page = handle.read()
        assert "shot-frame.js" in page and "const toPx" not in page, name


# ── The flag tunnel through the HTTP surface (docs/plan-finishing-options.md steps 9, 12, 13) ──

FLAG = {"id": "flag-polyester-117", "name": "Flag polyester 117 g", "bleed_mm": 15, "safe_mm": 60,
        "min_dpi": 100, "max_width_mm": 1600, "colour": "cmyk", "notes": "", "spec_position": "margin",
        "finishing": {"tunnel": {"widths_mm": [50, 90], "sides": ["left", "top"]}}}
FLAG_SIZE = {"material": "flag-polyester-117", "width": "800", "height": "2500"}
LEFT_TUNNEL = {"tunnel_left_mm": "90"}
BUSY_BLOCK_MM = 40


@pytest.fixture
def flag_client(client):
    materials.save_all([BANNER, FLAG], materials.DEFAULT_STORE)
    materials.load(force=True)
    return client


def _flag_artwork(page_mm, block_left_mm, pages=1):
    """A page of `page_mm` with one busy block BUSY_BLOCK_MM wide, `block_left_mm` from the page's left."""
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas as _canvas
    from test_regions import _checker_image

    pt = 72 / 25.4
    buffer = io.BytesIO()
    pdf = _canvas.Canvas(buffer, pagesize=(page_mm[0] * pt, page_mm[1] * pt))
    for _ in range(pages):
        pdf.drawImage(ImageReader(_checker_image()), block_left_mm * pt, page_mm[1] / 2 * pt,
                      width=BUSY_BLOCK_MM * pt, height=200 * pt)
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def _free_check(client, pdf_bytes, **form):
    answer = client.post("/api/check", data={"file": (io.BytesIO(pdf_bytes), "flaga.pdf"), **form},
                         content_type="multipart/form-data")
    assert answer.status_code == 200, answer.get_json()
    return answer.get_json()


def _safe_level(answer):
    return {c["id"]: c for c in answer["checks"]}["safe_area"]["level"]


def test_the_tunnel_fields_grow_the_cut_and_the_page_outside_the_typed_size(flag_client):
    answer = flag_client.post("/api/resolve", json={**FLAG_SIZE, "unit": "mm", "tunnel_left_mm": "90",
                                                    "tunnel_top_mm": "90"}).get_json()
    assert answer["item"]["netto_mm"] == [890, 2590]
    assert answer["item"]["brutto_mm"] == [920, 2620]
    assert answer["item"]["sewn_sides_mm"] == {"left": 90, "top": 90, "right": 0, "bottom": 0}
    assert "tunel" in answer["describe"]


def test_a_tunnel_the_material_does_not_offer_is_refused_in_polish(flag_client):
    for payload in ({**FLAG_SIZE, "tunnel_left_mm": "400"},                       # width not offered
                    {**FLAG_SIZE, "tunnel_right_mm": "90"},                       # side not offered
                    {"material": "banner-frontlit-510", "width": "800", "height": "900",
                     "tunnel_left_mm": "90"}):                                    # no tunnel at all
        answer = flag_client.post("/api/resolve", json={**payload, "unit": "mm"})
        assert answer.status_code == 400, payload
        assert answer.get_json()["code"] == "tunnel_not_offered"
        assert "nie jest dostępny" in answer.get_json()["error"]


def test_the_downloaded_tunnel_template_is_stamped_with_the_tunnel(flag_client):
    item = {**FLAG_SIZE, "unit": "mm", "tunnel_left_mm": "90", "tunnel_top_mm": "90"}
    resolved = flag_client.post("/api/resolve", json=item).get_json()
    sheet = flag_client.post("/api/template", json={"items": [item]}).data
    stamp = identify.read_stamp(sheet, 0)["stamp"]
    assert stamp["netto_mm"] == [890, 2590]
    assert stamp["sewn_sides_mm"]["left"] == 90 and stamp["finishing"] == {"tunnel": {"left": 90, "top": 90}}
    assert list(identify.page_size_mm(sheet, 0)) == pytest.approx(resolved["page_mm"], abs=0.5)


def test_the_free_road_measures_the_safe_area_from_the_flags_edge(flag_client):
    """Artwork 80 mm in from the cut: inside the 90 mm tunnel plus the 60 mm margin, outside the plain 60."""
    block_left = 15 + 80                                       # bleed + 80 mm from the cut
    with_tunnel = _free_check(flag_client, _flag_artwork((920, 2530), block_left),
                              **FLAG_SIZE, **LEFT_TUNNEL)
    assert with_tunnel["expected"]["netto_mm"] == [890, 2500]
    assert _safe_level(with_tunnel) != "green"
    without = _free_check(flag_client, _flag_artwork((830, 2530), block_left), **FLAG_SIZE)
    assert _safe_level(without) == "green"


def test_the_back_of_a_free_size_flag_is_judged_with_the_tunnel_mirrored(flag_client):
    page = (920, 2530)
    near_right = page[0] - 15 - 80 - BUSY_BLOCK_MM
    back = _free_check(flag_client, _flag_artwork(page, near_right), **FLAG_SIZE, **LEFT_TUNNEL, side="back")
    assert back["expected"]["sewn_sides_mm"]["right"] == 90 and back["expected"]["sewn_sides_mm"]["left"] == 0
    assert back["expected"]["safe_sides_mm"]["right"] == 150 and back["expected"]["safe_sides_mm"]["left"] == 60
    # The customer's choice stays in the front frame, for the settings card.
    assert back["expected"]["finishing"] == {"tunnel": {"left": 90}}
    assert _safe_level(back) != "green"
    near_left = _free_check(flag_client, _flag_artwork(page, 15 + 80), **FLAG_SIZE, **LEFT_TUNNEL, side="back")
    assert _safe_level(near_left) == "green"


def test_a_stamp_read_off_the_file_is_never_mirrored_again(flag_client):
    """Only a stamp WE build is mirrored for side=back; a file's own stamp already says which side it is."""
    sheet = flag_client.post("/api/template", json={"items": [{**FLAG_SIZE, "unit": "mm", **LEFT_TUNNEL}]}).data
    answer = _free_check(flag_client, sheet, side="back")
    assert answer["expected"]["sewn_sides_mm"]["left"] == 90


def test_without_a_tunnel_the_free_road_answers_byte_for_byte_as_before(client):
    sheet = client.post("/api/template", json={"items": [
        {"material": "banner-frontlit-510", "width": "100", "height": "50", "unit": "cm"}]}).data
    size = {"material": "banner-frontlit-510", "width": "1000", "height": "500"}
    token = _free_check(client, sheet, **size)["token"]
    empty_fields = {field: "" for field in ("tunnel_left_mm", "tunnel_top_mm", "tunnel_right_mm",
                                            "tunnel_bottom_mm")}
    bodies = [client.post(f"/api/recheck/{token}", data={**size, **extra},
                          content_type="multipart/form-data").get_data() for extra in ({}, empty_fields)]
    assert bodies[0] == bodies[1]


def test_a_batch_carries_the_tunnel_to_every_page(flag_client):
    pdf = _flag_artwork((920, 2620), 400, pages=2)
    answer = _free_check(flag_client, pdf, **FLAG_SIZE, tunnel_left_mm="90", tunnel_top_mm="90", pages="all")
    assert [page["expected"]["netto_mm"] for page in answer["pages"]] == [[890, 2590], [890, 2590]]
    assert all(page["expected"]["finishing"] == {"tunnel": {"left": 90, "top": 90}} for page in answer["pages"])


@pytest.mark.parametrize("path", ["/plik", "/szablony"])
def test_both_pages_load_the_shared_tunnel_picker(client, path):
    page = client.get(path).get_data(as_text=True)
    assert "finishing-fields.js" in page and 'id="tunnelBox"' in page


# ── /api/wiz: a customer's print file worn by the 3D model, as a design link ─────────────────

def _wiz_template(token, sides=1):
    materials.upsert_template({
        "token": token, "name": "Baner testowy 100x300", "page_mm": [1006.0, 3006.0],
        "trim_mm": [1000.0, 3000.0], "bleed_mm": 3.0, "safe_mm": 30.0, "sides": sides,
        "material": "banner-frontlit-510", "source_name": "t.pdf", "note": "",
        "outlines": [{"closed": True, "width_mm": 1000, "height_mm": 3000,
                      "origin_mm": [3, 3], "start": [3, 3],
                      "segments": [["l", 1003, 3], ["l", 1003, 3003], ["l", 3, 3003]],
                      "type": "cut", "safe_base": False}]})
    return token


def _solid_png(colour):
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (200, 600), colour).save(out, format="PNG")
    return out.getvalue()


def _coloured_pages_pdf(*colours):
    from reportlab.pdfgen import canvas as _canvas
    pt = 72 / 25.4
    buffer = io.BytesIO()
    pdf = _canvas.Canvas(buffer, pagesize=(100 * pt, 300 * pt))
    for colour in colours:
        pdf.setFillColorRGB(*colour)
        pdf.rect(0, 0, 100 * pt, 300 * pt, fill=1, stroke=0)
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def _wiz(client, token, data, filename="plik.pdf", **extra):
    return client.post(f"/api/wiz/{token}", data={"file": (io.BytesIO(data), filename), **extra},
                       content_type="multipart/form-data")


def _centre_rgb(png_bytes):
    from PIL import Image
    picture = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    return picture.getpixel((picture.width // 2, picture.height // 2))


def test_a_wiz_picture_is_a_design_link_without_a_back(client):
    token = _wiz_template("WizFront1")
    answer = _wiz(client, token, _solid_png((200, 30, 30)), "projekt.png")
    assert answer.status_code == 200, answer.get_json()
    body = answer.get_json()
    assert body["has_back"] is False
    assert body["model"] == f"/model/{token}?design={body['held']}"
    front = client.get(f"/api/designs/{body['held']}/png")
    assert front.status_code == 200 and front.mimetype == "image/png"
    assert _centre_rgb(front.data)[0] > 180
    assert client.get(f"/api/designs/{body['held']}/png?side=back").status_code == 404
    assert client.get(f"/api/designs/{body['held']}/pdf").status_code == 404     # a picture, never a PDF
    assert "const DESIGN_BACK = false" in client.get(body["model"]).get_data(as_text=True)


def test_the_model_link_carries_the_public_prefix(client):
    token = _wiz_template("WizPrefix1")
    body = client.post(f"/api/wiz/{token}", data={"file": (io.BytesIO(_solid_png((0, 0, 0))), "a.png")},
                       content_type="multipart/form-data",
                       headers={"X-Forwarded-Prefix": "/sprawdz"}).get_json()
    assert body["model"].startswith("/sprawdz/model/")


def test_a_two_page_file_on_a_two_sided_template_wears_page_two_as_the_back(client):
    token = _wiz_template("WizTwoSided1", sides=2)
    body = _wiz(client, token, _coloured_pages_pdf((0.9, 0.1, 0.1), (0.1, 0.1, 0.9))).get_json()
    assert body["has_back"] is True
    front = client.get(f"/api/designs/{body['held']}/png").data
    back = client.get(f"/api/designs/{body['held']}/png?side=back")
    assert back.status_code == 200 and back.data != front
    assert _centre_rgb(front)[0] > 180 and _centre_rgb(back.data)[2] > 180
    assert "const DESIGN_BACK = true" in client.get(body["model"]).get_data(as_text=True)


def test_a_one_sided_template_ignores_a_second_page(client):
    token = _wiz_template("WizOneSided1")
    body = _wiz(client, token, _coloured_pages_pdf((0.9, 0.1, 0.1), (0.1, 0.1, 0.9))).get_json()
    assert body["has_back"] is False


def test_a_file_back_is_worn_as_the_back(client):
    token = _wiz_template("WizFileBack1")
    body = _wiz(client, token, _solid_png((200, 30, 30)), "przod.png",
                file_back=(io.BytesIO(_solid_png((30, 30, 200))), "tyl.png")).get_json()
    assert body["has_back"] is True
    assert _centre_rgb(client.get(f"/api/designs/{body['held']}/png?side=back").data)[2] > 180


def test_wiz_refuses_an_unknown_template_and_a_missing_file(client):
    assert _wiz(client, "NieMaTakiego", _solid_png((0, 0, 0))).status_code == 404
    token = _wiz_template("WizNoFile1")
    answer = client.post(f"/api/wiz/{token}", data={}, content_type="multipart/form-data")
    assert answer.status_code == 400


def test_wiz_refuses_an_unreadable_file(client):
    token = _wiz_template("WizBroken1")
    assert _wiz(client, token, b"not a picture", "x.pdf").status_code == 422


def _wiz_scene(client, kind, query, data, filename="plik.pdf", **extra):
    return client.post(f"/api/wiz/scena/{kind}?{query}", data={"file": (io.BytesIO(data), filename), **extra},
                       content_type="multipart/form-data")


def test_a_banner_scene_wears_the_file_at_the_asked_size(client):
    body = _wiz_scene(client, "baner", "w=4000&h=1500", _solid_png((200, 30, 30)), "baner.png").get_json()
    assert body["model"] == f"/scena/baner?w=4000&h=1500&design={body['held']}"
    assert body["has_back"] is False
    assert _centre_rgb(client.get(f"/api/designs/{body['held']}/png").data)[0] > 180
    page = client.get(body["model"]).get_data(as_text=True)
    assert (_scene_cfg(page)["w"], _scene_cfg(page)["h"]) == (4000.0, 1500.0)
    assert "params.get('design')" in page and "if (false)" in page


def test_only_a_board_scene_takes_the_second_page_as_its_back(client):
    two_pages = _coloured_pages_pdf((0.9, 0.1, 0.1), (0.1, 0.1, 0.9))
    banner = _wiz_scene(client, "baner", "w=3000&h=1000", two_pages).get_json()
    assert banner["has_back"] is False and "sides=2" not in banner["model"]
    board = _wiz_scene(client, "plyta", "w=1200&h=800", two_pages).get_json()
    assert board["has_back"] is True
    assert board["model"] == f"/scena/plyta?w=1200&h=800&sides=2&design={board['held']}"
    page = client.get(board["model"]).get_data(as_text=True)
    assert _scene_cfg(page)["sides"] == 2 and "if (true)" in page


def test_a_scene_wiz_refuses_an_unknown_scene_a_missing_file_and_a_stranger(client, monkeypatch):
    assert _wiz_scene(client, "rakieta", "w=1&h=1", _solid_png((0, 0, 0)), "a.png").status_code == 404
    assert client.post("/api/wiz/scena/baner", data={}, content_type="multipart/form-data").status_code == 400
    assert _wiz_scene(client, "baner", "", b"not a picture").status_code == 422
    monkeypatch.setenv(app_module.SESSION_SECRET_ENV, SESSION_SECRET)
    assert _wiz_scene(client, "baner", "w=3000&h=1000", _solid_png((0, 0, 0)), "a.png").status_code == 401


def test_wiz_is_behind_the_session_gate(client, monkeypatch):
    monkeypatch.setenv(app_module.SESSION_SECRET_ENV, SESSION_SECRET)
    token = _wiz_template("WizGated1")
    assert _wiz(client, token, _solid_png((0, 0, 0))).status_code == 401
    assert client.post(f"/api/wiz/{token}", data={"file": (io.BytesIO(_solid_png((0, 0, 0))), "a.png")},
                       content_type="multipart/form-data", headers=_bearer()).status_code == 200


def test_the_wiz_front_is_the_picture_the_check_draws(client):
    """Same frame as /api/check for a page turned by /Rotate: the scene must wear what the check showed."""
    from PIL import Image, ImageChops
    data = _rotated_banner_pdf(inherited=False)
    checked = _png_rgb(_judged_as_banner(client, data, "baner.pdf")["preview_png"])
    body = _wiz(client, _wiz_template("WizRotate1"), data, "baner.pdf").get_json()
    worn = Image.open(io.BytesIO(client.get(f"/api/designs/{body['held']}/png").data)).convert("RGB")
    assert worn.size == checked.size
    assert max(channel_max for _, channel_max in ImageChops.difference(worn, checked).getextrema()) < 40


def test_an_editor_design_still_wears_its_page_and_has_no_back(client):
    from PIL import Image
    token = _wiz_template("WizEditor1")
    artwork = io.BytesIO()
    Image.new("RGB", (400, 1200), (20, 160, 60)).save(artwork, format="PNG")
    saved = client.post(f"/api/designs/{token}", content_type="multipart/form-data",
                        data={"artwork": (io.BytesIO(artwork.getvalue()), "projekt.png")})
    assert saved.status_code == 200, saved.get_json()
    held = saved.get_json()["held"]
    assert client.get(f"/api/designs/{held}/png").status_code == 200
    assert client.get(f"/api/designs/{held}/pdf").data.startswith(b"%PDF")
    assert client.get(f"/api/designs/{held}/png?side=back").status_code == 404
    assert "const DESIGN_BACK = false" in client.get(f"/model/{token}?design={held}").get_data(as_text=True)


def test_a_wiz_design_with_a_back_outlives_memory_in_the_designs_folder(client, monkeypatch, tmp_path):
    folder = tmp_path / "projekty"
    monkeypatch.setenv(app_module.DESIGNS_DIR_ENV, str(folder))
    token = _wiz_template("WizKept1", sides=2)
    body = _wiz(client, token, _coloured_pages_pdf((0.9, 0.1, 0.1), (0.1, 0.1, 0.9))).get_json()
    held = body["held"]
    assert sorted(path.name for path in folder.iterdir()) == [held + ".back.png", held + ".json", held + ".png"]
    app_module._held_uploads.clear()                       # the restart
    assert _centre_rgb(client.get(f"/api/designs/{held}/png").data)[0] > 180
    assert _centre_rgb(client.get(f"/api/designs/{held}/png?side=back").data)[2] > 180
    old = time.time() - app_module.DESIGN_KEEP_SECONDS - 60
    os.utime(folder / (held + ".png"), (old, old))
    assert client.get(f"/api/designs/{held}/png?side=back").status_code == 404
