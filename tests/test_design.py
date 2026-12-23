"""The design editor's server side (ROADMAP „Step 3: the design editor"): the sheet as a picture, the design back as a
stamped page, held for the check and for download.

Runs through Flask's test client — no server is started. A template is made the way the admin makes
one: a production PDF inspected, its cut line chosen, saved under a token.

Run: python -m pytest tests/test_design.py -q
"""
import io
import json
import os
import sys
import time

import pikepdf
import pytest
from PIL import Image
from reportlab.pdfgen import canvas

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from prepress import app as app_module  # noqa: E402
from prepress import design, identify, materials  # noqa: E402

TOKEN = "test-token-not-a-real-secret"
PT = 72 / 25.4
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


def _production_pdf(width_mm=500, height_mm=800):
    """A production template like the real ones: sheet frame, bleed, cut, safe (tests/test_templates.py)."""
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(width_mm * PT, height_mm * PT))
    pdf.rect(0.4 * PT, 0.4 * PT, (width_mm - 0.8) * PT, (height_mm - 0.8) * PT, stroke=1, fill=0)
    pdf.rect(20 * PT, 20 * PT, 460 * PT, 760 * PT, stroke=1, fill=0)     # bleed
    pdf.rect(30 * PT, 30 * PT, 440 * PT, 740 * PT, stroke=1, fill=0)     # cut
    pdf.rect(70 * PT, 70 * PT, 360 * PT, 660 * PT, stroke=1, fill=0)     # safe
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


@pytest.fixture
def template_token(client):
    """A template saved the admin's way, so every route under test sees a real one."""
    inspected = client.post("/api/admin/inspect", headers={"X-Admin-Token": TOKEN},
                            data={"file": (io.BytesIO(_production_pdf()), "szablon.pdf"), "page": "0"},
                            content_type="multipart/form-data")
    body = inspected.get_json()
    assert inspected.status_code == 200, body
    cut = next(candidate for candidate in body["candidates"] if candidate["outline"]["width_mm"] == 440.0)
    saved = client.post("/api/admin/templates", headers={"X-Admin-Token": TOKEN}, json={
        "name": "Flaga testowa", "bleed_mm": 20, "safe_mm": 45, "material": "banner-frontlit-510",
        "note": "", "page_mm": body["page_mm"], "outlines": [{**cut["outline"], "type": "cut"}]})
    assert saved.status_code == 200, saved.get_json()
    return saved.get_json()["template"]["token"]


def _artwork_png(width=400, height=640):
    """What the editor sends: the design on white, as a PNG of the sheet's pixel grid."""
    image = Image.new("RGB", (width, height), "white")
    image.paste((31, 107, 51), (40, 40, 200, 200))
    holder = io.BytesIO()
    image.save(holder, format="PNG")
    return holder.getvalue()


# ── The sheet as a picture ──────────────────────────────────────────────────

def test_the_sheet_comes_back_as_a_png_of_the_asked_size(client, template_token):
    answer = client.get(f"/api/templates/{template_token}/sheet.png")
    assert answer.status_code == 200
    assert answer.mimetype == "image/png"
    picture = Image.open(io.BytesIO(answer.data))
    assert max(picture.size) == app_module.DESIGN_SHEET_LONG_EDGE_PX
    # the sheet is 500 × 800 mm: the picture keeps the page's proportions
    assert abs(picture.size[0] / picture.size[1] - 500 / 800) < 0.01


def test_side_2_is_the_tys_page_of_a_two_sided_sheet_and_the_front_of_a_one_sided_one(client, template_token):
    """A two-sided wall's 3D back wears `?side=2`; a one-sided sheet has no second page to show."""
    sheet = lambda: client.get(f"/api/templates/{template_token}/sheet.png").data
    back = lambda: client.get(f"/api/templates/{template_token}/sheet.png?side=2").data
    assert back() == sheet()
    patched = client.patch(f"/api/admin/templates/{template_token}", headers={"X-Admin-Token": TOKEN}, json={"sides": 2})
    assert patched.status_code == 200, patched.get_json()
    assert back() != sheet()
    assert Image.open(io.BytesIO(back())).size == Image.open(io.BytesIO(sheet())).size


def test_an_unknown_template_has_no_sheet_and_no_editor(client):
    assert client.get("/api/templates/nie-ma/sheet.png").status_code == 404
    assert client.get("/projekt/nie-ma").status_code == 404


# ── The editor page ─────────────────────────────────────────────────────────

def test_the_editor_page_carries_the_template_and_its_scripts(client, template_token):
    answer = client.get(f"/projekt/{template_token}")
    assert answer.status_code == 200
    page = answer.get_data(as_text=True)
    assert f'data-token="{template_token}"' in page
    assert f"/api/templates/{template_token}/sheet.png" in page
    assert "designer-model.js" in page and "designer.js" in page
    assert 'id="design"' in page            # the canvas


# ── The design back as the filled template page ─────────────────────────────

def test_a_saved_design_is_a_stamped_page_of_the_template_size(client, template_token):
    saved = client.post(f"/api/designs/{template_token}",
                        data={"artwork": (io.BytesIO(_artwork_png()), "projekt.png"), "elements": "[]"},
                        content_type="multipart/form-data")
    body = saved.get_json()
    assert saved.status_code == 200, body
    assert body["held"] and body["pdf"].endswith(f"/api/designs/{body['held']}/pdf")

    pdf = client.get(body["pdf"])
    assert pdf.status_code == 200
    assert pdf.mimetype == "application/pdf"
    # the page is the template's page, and the stamp names the template, as the sheet's does
    assert [round(v) for v in identify.page_size_mm(pdf.data)] == [500, 800]
    stamp = identify.read_stamp(pdf.data)
    assert stamp, stamp["reason"]              # an Identification is truthy once a template was recognised
    assert stamp["stamp"]["template"] == template_token
    assert stamp["stamp"]["notes"] == [design.DEFAULT_NOTE]


def test_a_picture_larger_than_the_editor_makes_is_refused_before_it_is_decoded(client, template_token):
    from PIL import Image
    huge = io.BytesIO()
    Image.new("1", (8192, 8193)).save(huge, "PNG")      # one row over the ceiling; a few KB on the wire
    saved = client.post(f"/api/designs/{template_token}",
                        data={"artwork": (io.BytesIO(huge.getvalue()), "projekt.png"), "elements": "[]"},
                        content_type="multipart/form-data")
    assert saved.status_code == 400
    element = {"id": "a", "x": 1, "y": 1, "scale": 1, "rotation": 0, "width": 1, "height": 1}
    assert design._placements([element], {"a": huge.getvalue()}) == []
    assert design._placements([element] * (design.MAX_RASTER_ELEMENTS + 1), {"a": _artwork_png()}) == []


def _save_design(client, template_token, headers=None):
    saved = client.post(f"/api/designs/{template_token}",
                        data={"artwork": (io.BytesIO(_artwork_png()), "projekt.png"), "elements": "[]"},
                        content_type="multipart/form-data", headers=headers or {})
    assert saved.status_code == 200, saved.get_json()
    return saved.get_json()


def test_a_saved_design_is_rechecked_as_the_template_it_was_drawn_on(client, template_token):
    """The ROADMAP's claim: after the editor, everything is the existing loop."""
    body = _save_design(client, template_token)
    assert body["check"].endswith(f"/plik?held={body['held']}&name=projekt-{template_token}.pdf")
    assert body["model"].endswith(f"/model/{template_token}?design={body['held']}")
    judged = client.post(f"/api/recheck/{body['held']}", data={}, content_type="multipart/form-data")
    assert judged.status_code == 200, judged.get_json()
    verdict = judged.get_json()
    assert verdict["recognised"] is True
    assert verdict["template_token"] == template_token
    assert verdict["token"] == body["held"]


def test_a_design_saved_without_a_login_is_the_token_holder_s(client, template_token, monkeypatch):
    """The public editor saves with no session; the check happens logged in. The token is the key."""
    import jwt

    secret = "session-secret-not-a-real-one"
    monkeypatch.setenv(app_module.SESSION_SECRET_ENV, secret)
    body = _save_design(client, template_token)
    bearer = {"Authorization": "Bearer " + jwt.encode({"nip": "1111111111"}, secret, algorithm="HS256")}
    judged = client.post(f"/api/recheck/{body['held']}", data={}, content_type="multipart/form-data",
                         headers=bearer)
    assert judged.status_code == 200, judged.get_json()
    assert judged.get_json()["template_token"] == template_token


def test_a_design_saved_through_the_lan_door_opens_from_the_public_one(client, template_token, monkeypatch):
    """A design link is made to be sent on: saved behind the LAN door, it opens with no door and no
    session, by its token alone. An upload held for a re-check stays its owner's (test_app.py)."""
    monkeypatch.setenv(app_module.OPEN_HEADER_ENV, "X-Prepress-Open")
    body = _save_design(client, template_token, headers={"X-Prepress-Open": "1"})
    assert client.get(f"/api/designs/{body['held']}/png").status_code == 200
    assert client.get(f"/api/designs/{body['held']}/pdf").status_code == 200


def test_the_editor_returns_to_a_shop_only_on_a_listed_origin(client, template_token, monkeypatch):
    """`?return=` is an allowlist, not a Referer: an unlisted page gets no return link at all."""
    page = lambda url: client.get(f"/projekt/{template_token}?return={url}").get_data(as_text=True)  # noqa: E731
    assert 'data-return=""' in page("https://shop.example/produkt/brama/")        # nothing listed yet
    monkeypatch.setenv(app_module.RETURN_ORIGINS_ENV, "https://shop.example, http://127.0.0.1:9400")
    allowed = page("https://shop.example/produkt/brama/?x=1")
    assert 'data-return="https://shop.example/produkt/brama/?x=1"' in allowed
    assert 'id="shopLink"' in allowed
    assert 'data-return=""' in page("https://shop.example.evil/produkt/")
    assert 'data-return=""' in page("javascript:alert(1)")
    assert 'id="shopLink"' not in page("https://elsewhere.example/")
    assert _save_design(client, template_token)["png"].endswith("/png")


def test_the_design_is_a_texture_the_3d_scene_wears(client, template_token):
    body = _save_design(client, template_token)
    texture = client.get(f"/api/designs/{body['held']}/png")
    assert texture.status_code == 200
    assert texture.mimetype == "image/png"
    picture = Image.open(io.BytesIO(texture.data))
    assert max(picture.size) == app_module.DESIGN_TEXTURE_LONG_EDGE_PX
    assert abs(picture.size[0] / picture.size[1] - 500 / 800) < 0.01    # the whole page, as the scene maps it
    assert client.get("/api/designs/nie-ma/png").status_code == 404
    scene = client.get(f"/model/{template_token}?design={body['held']}")
    assert scene.status_code == 200
    assert "/api/designs/" in scene.get_data(as_text=True)


def _png(width, height, colour=(31, 107, 51), transparent=False):
    image = Image.new("RGBA" if transparent else "RGB", (width, height), (0, 0, 0, 0) if transparent else "white")
    image.paste(colour + ((255,) if transparent else ()), (0, 0, width, height // 2))
    holder = io.BytesIO()
    image.save(holder, format="PNG")
    return holder.getvalue()


def test_a_design_composed_from_its_elements_keeps_their_pixels(client, template_token):
    """A 400 px canvas is 20 dpi on the 500 mm page; the elements' own rasters are what goes on the page."""
    # On the 400 × 640 canvas (500 × 800 mm: 1.25 mm per canvas px): a logo 200 px wide at its 1000 own pixels
    # (1000 px over 250 mm = 101.6 dpi) and a text 240 × 60 px rasterised at 1200 × 300 (300 mm: 101.6 dpi).
    elements = [
        {"id": "logo", "type": "image", "src": "data:,", "x": 200, "y": 200, "scale": 1, "rotation": 0, "width": 200, "height": 100},
        {"id": "napis", "type": "text", "text": "LUXPOL", "colour": "#000", "size": 50, "x": 200, "y": 450, "scale": 1, "rotation": 0.3, "width": 240, "height": 60},
    ]
    saved = client.post(f"/api/designs/{template_token}", content_type="multipart/form-data", data={
        "artwork": (io.BytesIO(_artwork_png()), "projekt.png"),
        "elements": json.dumps(elements),
        "element-logo": (io.BytesIO(_png(1000, 500)), "logo.png"),
        "element-napis": (io.BytesIO(_png(1200, 300, transparent=True)), "napis.png"),
    })
    assert saved.status_code == 200, saved.get_json()
    pdf = client.get(saved.get_json()["pdf"]).data
    with pikepdf.open(io.BytesIO(pdf)) as document:
        widths = sorted(int(image.Width) for image in document.pages[0].get_images().values())
    assert widths == [1000, 1200]                   # the elements' pixels, not the 400 px canvas
    judged = client.post(f"/api/recheck/{saved.get_json()['held']}", data={}, content_type="multipart/form-data").get_json()
    assert judged["recognised"] is True
    assert judged["measured"]["min_dpi"] >= 100, judged["measured"]


def test_a_design_with_an_element_missing_its_raster_falls_back_to_the_canvas(client, template_token):
    elements = [{"id": "a", "type": "image", "src": "data:,", "x": 200, "y": 200, "scale": 1, "rotation": 0, "width": 200, "height": 100},
                {"id": "b", "type": "text", "text": "x", "colour": "#000", "size": 50, "x": 200, "y": 450, "scale": 1, "rotation": 0, "width": 240, "height": 60}]
    saved = client.post(f"/api/designs/{template_token}", content_type="multipart/form-data", data={
        "artwork": (io.BytesIO(_artwork_png()), "projekt.png"),
        "elements": json.dumps(elements),
        "element-a": (io.BytesIO(_png(1000, 500)), "a.png"),
    })
    assert saved.status_code == 200
    with pikepdf.open(io.BytesIO(client.get(saved.get_json()["pdf"]).data)) as document:
        widths = [int(image.Width) for image in document.pages[0].get_images().values()]
    assert widths == [400]                          # the whole canvas, nothing half-placed


def test_a_design_without_a_picture_is_refused(client, template_token):
    answer = client.post(f"/api/designs/{template_token}", data={"elements": "[]"},
                         content_type="multipart/form-data")
    assert answer.status_code == 400
    broken = client.post(f"/api/designs/{template_token}",
                         data={"artwork": (io.BytesIO(b"not a picture"), "projekt.png")},
                         content_type="multipart/form-data")
    assert broken.status_code == 400
    assert "zapisz" in broken.get_json()["error"].lower() or "read" in broken.get_json()["error"].lower()


def test_a_saved_design_outlives_memory_when_a_designs_folder_is_set(client, template_token, monkeypatch, tmp_path):
    """A design link is sent to other people: with PREPRESS_DESIGNS_DIR it survives the 30-minute hold
    and a restart; without it nothing is written."""
    unkept = _save_design(client, template_token)
    folder = tmp_path / "projekty"
    monkeypatch.setenv(app_module.DESIGNS_DIR_ENV, str(folder))
    kept = _save_design(client, template_token)
    assert sorted(path.name for path in folder.iterdir()) == [kept["held"] + ".json", kept["held"] + ".pdf"]
    app_module._held_uploads.clear()                       # the restart
    assert client.get(f"/api/designs/{kept['held']}/png").status_code == 200
    assert client.get(f"/api/designs/{kept['held']}/pdf").data.startswith(b"%PDF")
    assert client.get(f"/api/designs/{unkept['held']}/png").status_code == 404
    assert client.get("/api/designs/..%2F..%2Fsecret/pdf").status_code == 404
    # past its keep time it is gone
    old = time.time() - app_module.DESIGN_KEEP_SECONDS - 60
    os.utime(folder / (kept["held"] + ".pdf"), (old, old))
    assert client.get(f"/api/designs/{kept['held']}/png").status_code == 404


def test_an_expired_or_unknown_design_has_no_pdf(client):
    assert client.get("/api/designs/nie-ma/pdf").status_code == 404


def test_compose_refuses_a_template_without_a_page_size():
    with pytest.raises(design.DesignError):
        design.compose_pdf({"name": "bez strony"}, _artwork_png())
