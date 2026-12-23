"""Batch check: `pages=all` judges every page of one file and answers with one verdict for the order
(docs/plan-batch-check.md). Without `pages=all` nothing changes — proved against a snapshot of the
pre-batch app when one is present.

Run: python -m pytest tests/test_batch_check.py -q
"""
import importlib.util
import io
import os

import pytest

from test_app import BANNER, SESSION_SECRET, SHOWN_MM, _bearer, _rotated_banner_pdf, client  # noqa: F401
from prepress import app as app_module
from prepress import messages

HERE = os.path.dirname(os.path.abspath(__file__))
PARITY_SNAPSHOT = os.path.join(os.path.dirname(HERE), ".parity", "app_before.py")
BATCH_KEYS = {"token", "page_count", "next_page", "pages", "combined"}


def _two_item_sheet(client):
    return client.post("/api/template", json={"items": [
        {"material": "banner-frontlit-510", "width": "100", "height": "300", "unit": "cm"},
        {"material": "banner-frontlit-510", "width": "60", "height": "200", "unit": "cm"},
    ]}).data


def _painted(pdf_bytes):
    """Every page inked over, so each is a design rather than the bare template (which has no findings)."""
    import pikepdf
    from reportlab.pdfgen import canvas as rl_canvas
    source = pikepdf.open(io.BytesIO(pdf_bytes))
    overlays = []                                # kept alive: add_overlay borrows the page
    for page in source.pages:
        width, height = float(page.mediabox[2]), float(page.mediabox[3])
        ink = io.BytesIO()
        painter = rl_canvas.Canvas(ink, pagesize=(width, height))
        painter.setFillColorRGB(0.2, 0.4, 0.8)
        painter.rect(0, 0, width, height, fill=1, stroke=0)
        painter.save()
        overlays.append(pikepdf.open(ink))
        page.add_overlay(overlays[-1].pages[0])
    out = io.BytesIO()
    source.save(out)
    return out.getvalue()


def _blank_pages(count):
    import pikepdf
    document = pikepdf.new()
    for _ in range(count):
        document.add_blank_page(page_size=(400, 400))
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _with_blank_page(pdf_bytes):
    """The same PDF plus an unstamped blank page: a page the ladder cannot identify on its own."""
    import pikepdf
    with pikepdf.open(io.BytesIO(pdf_bytes)) as document:
        document.add_blank_page(page_size=(400, 400))
        out = io.BytesIO()
        document.save(out)
    return out.getvalue()


def _post(client, url, data, **kwargs):
    return client.post(url, data=data, content_type="multipart/form-data", **kwargs)


def _batch(client, pdf_bytes, **form):
    return _post(client, "/api/check", {"file": (io.BytesIO(pdf_bytes), "zamowienie.pdf"),
                                        "pages": "all", **form})


def _codes(answer):
    return {check["code"] for check in answer.get("checks", [])}


# ── Without pages=all, nothing changes ──────────────────────────────────────

def test_single_checks_carry_no_batch_keys(client):
    sheet = _painted(_two_item_sheet(client))
    first = _post(client, "/api/check", {"file": (io.BytesIO(sheet), "a.pdf")}).get_json()
    again = _post(client, f"/api/recheck/{first['token']}", {"page": "1"}).get_json()
    for answer in (first, again):
        assert answer["recognised"] is True
        assert not {"combined", "next_page", "pages"} & set(answer)
    # The single-page warning stays where it was: it is only dropped in a batch.
    assert "check.page_count.many" in _codes(first)
    assert first["preview_png"]


def test_an_unstamped_page_says_how_many_pages_the_file_has(client):
    answer = _post(client, "/api/check", {"file": (io.BytesIO(_blank_pages(2)), "x.pdf")}).get_json()
    assert answer["recognised"] is False and answer["page_count"] == 2


def _parity_inputs(client):
    """Every way out of the judgement, for the snapshot comparison."""
    import pikepdf
    from PIL import Image
    locked = io.BytesIO()
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(200, 200))
    pdf.save(locked, encryption=pikepdf.Encryption(user="x", owner="y"))
    png = io.BytesIO()
    Image.new("RGB", (40, 30), (20, 40, 200)).save(png, format="PNG")
    sheet = _two_item_sheet(client)
    unstamped = _with_blank_page(sheet)
    size = {"material": "banner-frontlit-510", "width": "100", "height": "200"}
    return [
        (b"%PDF-1.7 not a pdf", {}),
        (locked.getvalue(), {}),
        (sheet, {"page": "9"}),
        (sheet, {"page": "x"}),
        (sheet, {"template": "no-such-template"}),
        (sheet, {"material": "no-such-material", "width": "1", "height": "1"}),
        (png.getvalue(), {}),
        (png.getvalue(), size),
        (unstamped, {"page": "2"}),
        (sheet, {}),
        (sheet, {"page": "1", "side": "back"}),
        (_rotated_banner_pdf(False), size),
    ]


def test_without_pages_all_every_answer_is_byte_for_byte_the_old_one(client, monkeypatch):
    if not os.path.exists(PARITY_SNAPSHOT):
        pytest.skip("no pre-batch snapshot of app.py (.parity/app_before.py) to compare against")
    spec = importlib.util.spec_from_file_location("prepress._app_before", PARITY_SNAPSHOT)
    before = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(before)
    for data, form in _parity_inputs(client):
        answers = []
        for module in (before, app_module):
            with module.app.test_request_context():
                response = module.app.make_response(
                    module._judge(data, "plik.pdf", form, "a-token-held-nowhere"))
                answers.append((response.status_code, response.get_data()))
        (old_status, old_body), (new_status, new_body) = answers
        assert new_status == old_status, form
        if new_body != old_body:
            # The one addition the plan allows: page_count on the two unrecognised answers.
            new = app_module.app.json.loads(new_body)
            assert new.get("recognised") is False and new.pop("page_count") >= 1, form
            assert new == app_module.app.json.loads(old_body), form


# ── Messages ────────────────────────────────────────────────────────────────

def test_the_two_new_messages_render():
    assert messages.render("batch_too_many_pages", {"pages": 63, "limit": 50}) == (
        "Plik ma 63 stron — naraz sprawdzamy najwyżej 50. Podziel plik albo sprawdzaj strony pojedynczo.")
    assert messages.render("summary.incomplete", {"count": 2, "pages": "3, 9"}) == "BEZ OCENY (2): strony 3, 9"


# ── The combined verdict ────────────────────────────────────────────────────

def _record(state="judged", *problems):
    levels = {level for level, _ in problems}
    return {"state": state, "level": "red" if "red" in levels else "amber" if levels else "green",
            "problems": [{"level": level, "code": code, "title": code.upper()} for level, code in problems],
            "template_token": None}


def test_the_combined_level_and_summary():
    combined = app_module._combined
    green = combined(2, {0: _record(), 1: _record()}, {})
    assert green["level"] == "green" and green["complete"] is True
    assert green["summary"] == messages.render("summary.ok")
    amber = combined(2, {0: _record("judged", ("amber", "check.a")), 1: _record()}, {})
    assert amber["level"] == "amber"
    # Red outranks a missing page; a missing page outranks amber.
    assert combined(3, {0: _record("judged", ("red", "check.r"))}, {})["level"] == "red"
    missing = combined(3, {0: _record("judged", ("amber", "check.a")), 1: _record("unjudged")}, {})
    assert missing["level"] == "incomplete" and missing["complete"] is False
    assert missing["judged"] == [0] and missing["unjudged"] == [1]
    assert missing["summary"].endswith("BEZ OCENY (2): strony 2, 3")
    bare = combined(2, {0: _record(), 1: _record("bare")}, {})
    assert bare["level"] == "incomplete" and bare["complete"] is True and bare["unjudged"] == [1]
    # The same finding on many pages is one item, and a record past the last page is ignored.
    many = combined(2, {page: _record("judged", ("red", "check.bleed")) for page in range(5)}, {})
    assert many["summary"] == "BŁĘDY (1): CHECK.BLEED" and many["judged"] == [0, 1]


def test_a_single_recheck_updates_the_combined_verdict(client):
    pdf = _with_blank_page(_painted(client.post("/api/template", json={"items": [
        {"material": "banner-frontlit-510", "width": "100", "height": "300", "unit": "cm"}]}).data))
    batch = _batch(client, pdf).get_json()
    assert batch["combined"]["level"] == "incomplete" and batch["combined"]["unjudged"] == [1]
    page = _post(client, f"/api/recheck/{batch['token']}", {
        "page": "1", "material": "banner-frontlit-510", "width": "100", "height": "100"}).get_json()
    assert page["recognised"] is True and page["page"] == 1
    assert page["combined"]["judged"] == [0, 1] and page["combined"]["unjudged"] == []
    assert "BEZ OCENY" not in page["combined"]["summary"]


# ── The batch itself ────────────────────────────────────────────────────────

def test_a_generator_pdf_is_judged_page_by_page_by_its_own_stamps(client):
    answer = _batch(client, _painted(_two_item_sheet(client)))
    assert answer.status_code == 200
    body = answer.get_json()
    assert set(body) == BATCH_KEYS and body["next_page"] is None and body["page_count"] == 2
    assert [page["page"] for page in body["pages"]] == [0, 1]
    assert [page["expected"]["netto_mm"] for page in body["pages"]] == [[1000, 3000], [600, 2000]]
    for page in body["pages"]:
        assert page["status"] == 200 and page["recognised"] is True
        assert page["preview_png"] is None
        assert "check.page_count.many" not in _codes(page)
    assert body["combined"]["complete"] is True and body["combined"]["judged"] == [0, 1]


def test_over_the_cap_is_refused_and_the_token_still_works(client, monkeypatch):
    monkeypatch.setattr(app_module, "MAX_BATCH_PAGES", 1)
    answer = _batch(client, _two_item_sheet(client))
    assert answer.status_code == 400
    body = answer.get_json()
    assert body["code"] == "batch_too_many_pages" and body["page_count"] == 2
    assert "najwyżej 1" in body["error"]
    single = _post(client, f"/api/recheck/{body['token']}", {"page": "1"})
    assert single.status_code == 200 and single.get_json()["recognised"] is True


def test_a_spent_time_budget_still_judges_one_page_and_continues(client, monkeypatch):
    monkeypatch.setattr(app_module, "BATCH_TIME_BUDGET_SECONDS", 0)
    first = _batch(client, _two_item_sheet(client)).get_json()
    assert [page["page"] for page in first["pages"]] == [0] and first["next_page"] == 1
    assert first["combined"]["complete"] is False
    rest = _post(client, f"/api/recheck/{first['token']}",
                 {"pages": "all", "page": str(first["next_page"])}).get_json()
    assert [page["page"] for page in rest["pages"]] == [1] and rest["next_page"] is None
    assert rest["combined"]["complete"] is True


def test_a_continuation_from_another_caller_is_gone(client, monkeypatch):
    monkeypatch.setenv(app_module.SESSION_SECRET_ENV, SESSION_SECRET)
    monkeypatch.setattr(app_module, "BATCH_TIME_BUDGET_SECONDS", 0)
    mine = _post(client, "/api/check", {"file": (io.BytesIO(_two_item_sheet(client)), "a.pdf"),
                                        "pages": "all"}, headers=_bearer("1111111111")).get_json()
    theirs = _post(client, f"/api/recheck/{mine['token']}", {"pages": "all", "page": "1"},
                   headers=_bearer("2222222222"))
    assert theirs.status_code == 410


def test_a_turned_page_inside_a_batch_is_measured_the_way_it_is_shown(client):
    import pikepdf
    with pikepdf.open(io.BytesIO(_rotated_banner_pdf(False))) as document:
        document.pages.append(document.pages[0])
        out = io.BytesIO()
        document.save(out)
    body = _batch(client, out.getvalue(), material="banner-frontlit-510", width="100",
                  height="200").get_json()
    assert len(body["pages"]) == 2
    for page in body["pages"]:
        assert [round(v) for v in page["page_mm"]] == list(SHOWN_MM)
        checks = {check["id"]: check for check in page["checks"]}
        assert checks["page_size"]["level"] == "green"
        assert checks["orientation"]["code"] == "check.orientation.pdf_rotate"


def test_an_unreadable_file_answers_once_before_any_page(client):
    body = _batch(client, b"%PDF-1.7 not a pdf").get_json()
    assert body == {"recognised": False, "reason": "The file could not be read."}


# ── The check page and the report ───────────────────────────────────────────

def test_the_check_page_has_the_batch_hooks(client):
    page = client.get("/plik").get_data(as_text=True)
    assert "batch-pages.js" in page
    assert 'id="batchLine"' in page and 'aria-live="polite"' in page
    assert "body.append('pages', 'all')" in page
    assert "PrepressBatchPages.reportRows" in page


def test_a_fifty_page_report_is_accepted_and_more_rows_are_refused(client, monkeypatch):
    from prepress import report
    built = []
    monkeypatch.setattr(report, "build_pdf", lambda payload, brand: built.append(payload) or b"%PDF-1.4")
    rows = [{"level": "info", "title": f"Strona {i}", "detail": ""} for i in range(app_module.MAX_REPORT_ROWS)]
    assert client.post("/api/report", json={"filename": "z.pdf", "checks": rows}).status_code == 200
    assert len(built[0]["checks"]) == 500
    too_many = rows + [rows[0]]
    assert client.post("/api/report", json={"filename": "z.pdf", "checks": too_many}).status_code == 400
