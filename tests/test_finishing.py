"""Finishing options: a tunnel the customer adds to a flag, per side, ADDED outside the typed size.

The owner's model (2026-11-19): the typed size is the visible flag; the cut and the page grow on the
tunnel sides; the safe margin is measured from the flag's edge; bleed is the same on all four sides;
the back of a two-sided flag is checked with the tunnel mirrored. A material that offers no tunnel
must produce exactly what it produced before.

Run: python -m pytest tests/test_finishing.py -q
"""
import io
import json
import os
import shutil
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from prepress import (
    from_template,
    generate,
    identify,
    item,
    materials,
    messages,
    rules,
    shape,
)

PT = 72 / 25.4
EXAMPLE_STORE = os.path.join(os.path.dirname(HERE), "materials.example.json")

FLAG = {"id": "flaga-test", "name": "Flaga testowa", "bleed_mm": 15.0, "safe_mm": 60.0,
        "max_width_mm": 1600.0, "spec_position": "margin",
        "finishing": {"tunnel": {"widths_mm": [50.0, 90.0], "sides": ["left", "top"]}}}
TUNNEL_90_90 = {"tunnel": {"left": 90.0, "top": 90.0}}


def _store(tmp_path, entries):
    path = tmp_path / "materials.json"
    path.write_text(json.dumps({"materials": entries}), encoding="utf-8")
    return str(path)


def _material(**extra):
    return {"id": "flaga-x", "name": "Flaga", "bleed_mm": 15, "safe_mm": 60, **extra}


# ── The material field ─────────────────────────────────────────────────────

def test_a_tunnel_is_stored_sorted_deduplicated_and_in_side_order(tmp_path):
    path = _store(tmp_path, [])
    stored = materials.upsert(_material(finishing={"tunnel": {"widths_mm": [90, "50", 90],
                                                              "sides": ["top", "LEFT"]}}), path)
    assert stored["finishing"] == {"tunnel": {"widths_mm": [50.0, 90.0], "sides": ["left", "top"]}}
    assert materials.load(path, force=True)[0]["finishing"] == stored["finishing"]


@pytest.mark.parametrize("finishing, because", [
    ("tunnel", "finishing must be an object"),
    ({"tunnel": [50]}, "finishing.tunnel must be an object"),
    ({"tunnel": {"widths_mm": [50], "sides": ["front"]}}, "Unknown tunnel side"),
    ({"tunnel": {"widths_mm": ["abc"], "sides": ["left"]}}, "must be a number"),
    ({"tunnel": {"widths_mm": [True], "sides": ["left"]}}, "must be a number"),
    ({"tunnel": {"widths_mm": [-5], "sides": ["left"]}}, "not possible"),
])
def test_a_bad_tunnel_is_refused_with_a_reason(finishing, because, tmp_path):
    with pytest.raises(materials.MaterialError, match=because):
        materials.upsert(_material(finishing=finishing), _store(tmp_path, []))


@pytest.mark.parametrize("finishing", [
    {}, {"hem": {"sides": ["bottom"]}}, {"tunnel": {"widths_mm": [], "sides": ["left"]}},
    {"tunnel": {"widths_mm": [50], "sides": []}},
])
def test_no_tunnel_offered_leaves_no_finishing_key(finishing, tmp_path):
    stored = materials.upsert(_material(finishing=finishing), _store(tmp_path, []))
    assert "finishing" not in stored


def test_a_save_without_the_key_keeps_the_tunnel_and_an_empty_one_clears_it(tmp_path):
    path = _store(tmp_path, [])
    offered = {"tunnel": {"widths_mm": [50.0], "sides": ["left"]}}
    materials.upsert(_material(finishing=offered), path)
    assert materials.upsert(_material(name="Flaga 2"), path)["finishing"] == offered
    assert "finishing" not in materials.upsert(_material(finishing={}), path)


# ── The request fields and resolve ─────────────────────────────────────────

def test_empty_tunnel_fields_are_no_tunnel_not_a_refusal():
    assert item.finishing_from_request({}) is None
    assert item.finishing_from_request({f"tunnel_{s}_mm": "" for s in ("left", "top", "right",
                                                                       "bottom")}) is None
    assert item.finishing_from_request({"tunnel_left_mm": "0", "tunnel_top_mm": None}) is None
    assert item.finishing_from_request({"tunnel_left_mm": 0.0, "tunnel_top_mm": "0,0",
                                        "tunnel_right_mm": "0.0"}) is None
    assert item.finishing_from_request({"tunnel_left_mm": "90", "tunnel_top_mm": 50}) == {
        "tunnel": {"left": 90.0, "top": 50.0}}
    with pytest.raises(item.ItemError) as refused:
        item.finishing_from_request({"tunnel_left_mm": "abc"})
    assert refused.value.notice["code"] == "not_a_number"


def test_without_a_tunnel_the_example_store_resolves_and_stamps_exactly_as_before():
    """Byte-level proof was taken once against a pre-change capture (resolve, stamp, page content
    stream, page size and label for every example material); this pins the parts that are plain data
    and that the new argument changes nothing."""
    store = materials.load(EXAMPLE_STORE, force=True)
    for material in store:
        plain = item.resolve(material, 1000, 500, label="L")
        assert item.resolve(material, 1000, 500, label="L", finishing=None) == plain
        assert item.resolve(material, 1000, 500, label="L", finishing={"tunnel": {}}) == plain
        assert "sewn_sides_mm" not in plain and "finishing" not in plain
    banner = next(m for m in store if m["id"] == "banner-frontlit-510")
    assert generate.stamp_payload(item.resolve(banner, 1000, 500, label="L")) == {
        "v": 1, "material": "banner-frontlit-510", "netto_mm": [1000.0, 500.0], "bleed_mm": 20.0,
        "safe_mm": 30.0, "scale": 1, "label": "L", "strip_mm": 0.0}


def test_a_tunnel_grows_the_cut_and_the_page_but_not_the_visible_flag():
    resolved = item.resolve(FLAG, 800, 2500, finishing=TUNNEL_90_90)
    assert resolved["netto_mm"] == (890.0, 2590.0)
    assert resolved["brutto_mm"] == (920.0, 2620.0)
    assert resolved["safe_mm_box"] == (680.0, 2380.0)          # 800 − 2·60, 2500 − 2·60
    assert resolved["sewn_sides_mm"] == {"left": 90.0, "top": 90.0, "right": 0.0, "bottom": 0.0}
    assert resolved["safe_total_sides_mm"] == {"left": 150.0, "top": 150.0, "right": 60.0,
                                               "bottom": 60.0}
    assert resolved["finishing"] == TUNNEL_90_90


def test_each_side_takes_its_own_width():
    resolved = item.resolve(FLAG, 800, 2500, finishing={"tunnel": {"left": 90.0, "top": 50.0}})
    assert resolved["netto_mm"] == (890.0, 2550.0)
    assert resolved["safe_total_sides_mm"] == {"left": 150.0, "top": 110.0, "right": 60.0,
                                               "bottom": 60.0}


@pytest.mark.parametrize("material, finishing", [
    (FLAG, {"tunnel": {"right": 90.0}}),                               # side not offered
    (FLAG, {"tunnel": {"left": 70.0}}),                                # width not offered
    ({**FLAG, "finishing": None}, {"tunnel": {"left": 90.0}}),         # no tunnel at all
])
def test_a_tunnel_the_material_does_not_offer_is_refused(material, finishing):
    with pytest.raises(item.ItemError) as refused:
        item.resolve(material, 800, 2500, finishing=finishing)
    assert refused.value.notice["code"] == "tunnel_not_offered"


def test_the_roll_is_judged_on_the_cut_not_the_typed_size():
    """1500 + 2·15 fits a 1600 roll; with a 90 mm tunnel the cut is 1590 + 30 and does not."""
    assert item.resolve(FLAG, 1500, 3000)["panels"] == 1
    assert item.resolve(FLAG, 1500, 3000, finishing={"tunnel": {"left": 90.0}})["panels"] == 2


def test_the_label_names_the_flag_the_tunnel_and_the_cut():
    text = item.describe(item.resolve(FLAG, 800, 2500,
                                      finishing={"tunnel": {"left": 90.0, "top": 50.0}}))
    assert "flaga 800×2500 mm + tunel: lewa 90, góra 50 mm" in text
    assert "cięcie 890×2550 mm" in text and "od krawędzi flagi" in text


def test_the_refusal_names_what_is_offered_and_a_shop_may_reword_it():
    values = {"side": "prawa", "width": "70", "widths": "50, 90", "sides": "lewa, góra"}
    assert messages.render("tunnel_not_offered", values) == (
        "Na tym materiale tunel 70 mm po stronie: prawa nie jest dostępny. "
        "Dostępne szerokości: 50, 90 mm, strony: lewa, góra.")
    assert messages.render("tunnel_not_offered", values,
                           {"tunnel_not_offered": "Brak tunelu {width} ({side})"}) == "Brak tunelu 70 (prawa)"
    assert "tunnel_not_offered" not in messages.INFO_CODES


# ── The downloaded template ────────────────────────────────────────────────

def _operations(pdf_bytes):
    import pikepdf

    with pikepdf.open(io.BytesIO(pdf_bytes)) as pdf:
        return [(str(op), [float(v) for v in operands])
                for operands, op in pikepdf.parse_content_stream(pdf.pages[0])
                if str(op) in ("re", "m")]


def test_the_stamp_and_the_page_carry_the_tunnel():
    resolved = item.resolve(FLAG, 800, 2500, finishing=TUNNEL_90_90)
    stamp = generate.stamp_payload(resolved)
    assert stamp["netto_mm"] == [890.0, 2590.0]
    assert stamp["sewn_sides_mm"] == {"left": 90.0, "top": 90.0, "right": 0.0, "bottom": 0.0}
    assert stamp["safe_total_sides_mm"]["left"] == 150.0
    assert stamp["finishing"] == TUNNEL_90_90
    pdf_bytes = generate.build_pdf([resolved])
    assert identify.page_size_mm(pdf_bytes) == pytest.approx((920.0, 2620.0), abs=0.01)


def test_the_sew_line_and_the_safe_rectangle_sit_at_the_tunnel_insets():
    """Page 920 × 2620 mm, y up: sew lines at x = 15 + 90 and y = 2620 − 15 − 90; the safe box from
    x 165 to 845 and y 75 to 2455 (tunnel plus margin on the left and the top)."""
    operations = _operations(generate.build_pdf([item.resolve(FLAG, 800, 2500,
                                                              finishing=TUNNEL_90_90)]))
    rects = [values for op, values in operations if op == "re"]
    assert any(v == pytest.approx([165 * PT, 75 * PT, 680 * PT, 2380 * PT], abs=0.01) for v in rects)
    moves = [values for op, values in operations if op == "m"]
    assert any(v == pytest.approx([105 * PT, 15 * PT], abs=0.01) for v in moves)       # left sew
    assert any(v == pytest.approx([15 * PT, 2515 * PT], abs=0.01) for v in moves)      # top sew


def test_the_spec_panel_lives_in_the_visible_flag_not_on_the_tunnel(monkeypatch):
    seen = {}
    monkeypatch.setattr(generate.specblock, "draw",
                        lambda pdf, entry, *rest: seen.setdefault("box", entry.get("safe_box_mm")))
    generate.build_pdf([item.resolve({**FLAG, "spec_position": "panel"}, 800, 2500,
                                     finishing=TUNNEL_90_90)])
    assert seen["box"] == pytest.approx((165.0, 75.0, 845.0, 2455.0))


# ── Reading it back ────────────────────────────────────────────────────────

def test_a_returned_tunnel_template_is_judged_per_side_and_its_back_mirrored():
    resolved = item.resolve(FLAG, 800, 2500, finishing=TUNNEL_90_90)
    stamp = identify.read_stamp(generate.build_pdf([resolved]))["stamp"]
    front = identify.stamped_geometry(stamp)
    assert front["safe_sides_mm"] == resolved["safe_total_sides_mm"]
    assert front["brutto_mm"] == (920.0, 2620.0)
    assert front["finishing"] == TUNNEL_90_90
    back = identify.stamped_geometry({**stamp, "mirrored": True})
    assert back["safe_sides_mm"] == {"left": 60.0, "top": 150.0, "right": 150.0, "bottom": 60.0}
    assert back["sewn_sides_mm"]["right"] == 90.0 and back["sewn_sides_mm"]["left"] == 0.0
    assert back["finishing"] == TUNNEL_90_90                  # the order, in the front frame


def _two_sided_template(**extra):
    square = {"start": (100.0, 100.0), "closed": True,
              "segments": [("l", (500.0, 100.0)), ("l", (500.0, 900.0)), ("l", (100.0, 900.0)),
                           ("l", (100.0, 100.0))]}
    outline = {**shape.serialise(square), "type": "cut", "safe_base": False}
    return {"token": "t2", "name": "Flaga dwustronna", "page_mm": [600.0, 1000.0],
            "outlines": [outline], "bleed_mm": 0.0, "safe_mm": 30.0, "sides": 2,
            "sewn_sides_mm": {"left": 90.0, "top": 0.0, "right": 0.0, "bottom": 0.0}, **extra}


def test_the_back_of_a_stored_two_sided_template_is_checked_with_the_tunnel_mirrored():
    """The gap this closes existed before the tunnel option: the back page was drawn mirrored and
    stamped `mirrored`, but checked with the tunnel still on the left."""
    pdf_bytes = from_template.build_pdf(_two_sided_template())
    front = identify.stamped_geometry(identify.read_stamp(pdf_bytes, 0)["stamp"])
    back = identify.stamped_geometry(identify.read_stamp(pdf_bytes, 1)["stamp"])
    assert (front["safe_sides_mm"]["left"], front["safe_sides_mm"]["right"]) == (120.0, 30.0)
    assert (back["safe_sides_mm"]["left"], back["safe_sides_mm"]["right"]) == (30.0, 120.0)


def test_a_back_that_is_its_own_print_keeps_the_tunnel_where_it_is():
    pdf_bytes = from_template.build_pdf(_two_sided_template(back_mirrored=False))
    back = identify.stamped_geometry(identify.read_stamp(pdf_bytes, 1)["stamp"])
    assert (back["safe_sides_mm"]["left"], back["safe_sides_mm"]["right"]) == (120.0, 30.0)


def test_the_safe_area_message_states_the_largest_side():
    expected = {"safe_mm": 60.0, "safe_sides_mm": {"left": 150.0, "top": 110.0, "right": 60.0,
                                                   "bottom": 60.0}}
    found = rules.check_safe_area({"safe_intrusion_mm": 12.0}, expected)
    assert found["values"]["safe"] == "150"
    assert rules.check_safe_area({"safe_intrusion_mm": 12.0},
                                 {"safe_mm": 60.0, "safe_sides_mm": None})["values"]["safe"] == "60"


# ── The shared control (JavaScript) ────────────────────────────────────────

def test_the_tunnel_control_under_node():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is not installed; the JavaScript tests need it")
    result = subprocess.run([node, os.path.join(HERE, "finishing_fields.test.js")],
                            capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stderr or result.stdout
    assert "finishing_fields: ok" in result.stdout
