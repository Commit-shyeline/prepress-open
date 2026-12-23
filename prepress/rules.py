"""The rule runner: the rules, none of whose words or severities live in this file.

A rule is a function of `(facts, expected, material)` returning a finding or None.

    facts     what was measured or read off the returned file — `measure.py` for what the ink does,
              `structure.py` for what the PDF declares about itself
    expected  the geometry the template was issued with, from the stamp
    material  the shop's own numbers, which is where every threshold comes from

Three things are deliberately NOT in this file:

* the thresholds — bleed, safe margin, resolution floor and whether a material is cut work all come
  from the material an admin edits;
* the words — a rule emits a CODE plus numbers, and `messages.py` turns that into a sentence the shop
  can rewrite. The engine was never allowed to write a customer-facing sentence, and the rules used
  to be the one place that broke that;
* the severity — a shop, or one material, may silence any rule or move it between amber and red,
  because "how bad is this" is a business judgement. RGB on a backlit banner and RGB on a fine-art
  print are not the same problem, and only the shop knows which is which.

A finding always carries its `id`, so a shop's severity choices survive a rewording, and the `values`
behind the text, so a UI can show the numbers without parsing a sentence.
"""
from . import item, messages, structure

LEVELS = ("red", "amber", "green", "info")
LEVEL_ORDER = {"red": 0, "amber": 1, "info": 2, "green": 3}

# How close is close enough. A designer's export rounds, and a PDF stores points, so demanding exact
# millimetres would fail every real file — 0.5 mm is under the width of a trim line.
TOLERANCE_MM = 0.5


def _size_tolerance_mm(dimension_mm):
    """A size comparison's tolerance, proportional to what is being compared.

    0.5 mm is the right bar for a business card and paper-thinking for a flag: this morning's real
    a customer's files measure 800.0 x 2400.0 against a 800.8 x 2400.8 template — 0.03 % out, less than
    textile stretches when you look at it — and a flat TOLERANCE_MM flagged them RED. 0.1 % of the
    dimension, floored at the flat tolerance, keeps the card strict and stops failing flags over
    less than a millimetre per metre.
    """
    return max(TOLERANCE_MM, dimension_mm * 0.001)

# How many names to list before a report turns into a wall of text.
MAX_NAMES_LISTED = 4

# The shop default for the text rule, whose threshold a material may override (`min_text_mm`). The
# number is the in-house engine's: 10 mm is the smallest lettering that survives a large-format RIP
# and reads from where a banner is seen. The split rule has no threshold of its own — it asks the
# material's roll width, through `item.panel_count`.
DEFAULT_MIN_TEXT_MM = 10.0
# How much bigger than the finished size a NON-cut file may be and still be finishing (a tunnel, a
# sleeve, a hem, a pocket) rather than a wrong size (`finishing_mm` on the material overrides).
DEFAULT_FINISHING_MM = 500.0
# Two faces side by side: halving must land within the finishing allowance AND within a factor of
# two of the ordered size — geometry alone cannot otherwise tell two flag faces from a sheet of
# twenty labels (the in-house engine learned this on `etykiety-flagi_7x3,7cm` on A4).
TWO_UP_MAX_FACTOR = 2.0
# A file drawn at 1:N. Templates come at 1:1 up to 1:10 (`item.choose_scale`), so those are the
# scales a returned file can honestly be in.
SCALES_RECOGNISED = range(2, 11)


def _finding(rule_id, level, outcome, regions=None, **values):
    """A finding as a code plus its numbers. The words are looked up later, from the shop's wording.

    `regions` — [x, y, w, h] rectangles in artwork millimetres, top-left frame — is WHERE the
    finding sits, when the measurement knows. A page overlay or a 3D model paints them; the text
    report simply ignores them. Absent (not an empty list) when a finding has no geometry.
    """
    found = {"id": rule_id, "level": level, "code": f"check.{rule_id}.{outcome}", "values": values}
    if regions:
        found["regions"] = regions
    return found


def _mm(value):
    return f"{value:.0f}"


# ── Geometry: the template against what came back ────────────────────────────

def check_page_size(facts, expected, material=None):
    """The returned page must be a size the template could have produced.

    TWO heights are acceptable, not one. The template page is the artwork plus a spec strip below it,
    and a designer who exports the artwork alone — dropping the strip — has done nothing wrong.
    Failing that would reject correct work, so both pass, in either orientation.
    """
    strip = expected.get("strip_mm", 0.0)
    width = expected["brutto_mm"][0] / expected["scale"]
    art_height = expected["brutto_mm"][1] / expected["scale"]
    candidates = {(width, art_height + strip), (width, art_height)}
    actual_w, actual_h = facts["page_mm"]

    for candidate in candidates:
        if _close((actual_w, actual_h), candidate):
            return _finding("page_size", "green", "ok",
                            page_w=_mm(actual_w), page_h=_mm(actual_h))
    for candidate in candidates:
        if _close((actual_h, actual_w), candidate):
            return _finding("page_size", "amber", "rotated",
                            expected_w=_mm(candidate[0]), expected_h=_mm(candidate[1]),
                            page_w=_mm(actual_w), page_h=_mm(actual_h))
    # A page that is the artwork at 1:N is not a wrong size, it is a scaled file — common for
    # large format, where a 1:1 PDF of a 10 m banner cannot exist. Said as information; the
    # resolution, text and safe-area numbers are already at full size, because the check measures
    # such a file at the scale it was drawn at (`drawn_scale`).
    divisor = drawn_scale(facts["page_mm"], expected)
    if divisor > 1:
        return _finding("page_size", "info", "scaled", scale=divisor,
                        expected_w=_mm(width), expected_h=_mm(art_height),
                        page_w=_mm(actual_w), page_h=_mm(actual_h))
    actual, brutto = (actual_w, actual_h), (width, art_height)
    values = {"expected_w": _mm(width), "expected_h": _mm(art_height + strip),
              "page_w": _mm(actual_w), "page_h": _mm(actual_h)}
    # The finished size exactly, on a material that wants bleed: the commonest real mistake, and
    # a different one from a wrong size — the artwork is right, the bleed was never added.
    netto = tuple(v / expected["scale"] for v in expected["netto_mm"])
    if expected["bleed_mm"] > 0 and (_close(actual, netto) or _close((actual_h, actual_w), netto)):
        return _finding("page_size", "amber", "no_bleed", bleed=_mm(expected["bleed_mm"]), **values)
    # Cut work: "3 mm spadu" is added per edge by some and per dimension by others, so anything
    # from the finished size up to twice the bleed per side is a correctly prepared plate (the
    # in-house engine's `_oversize_is_bleed`). Less than a millimetre of growth is no bleed at all.
    if (material or {}).get("cut_path") and expected["bleed_mm"] > 0:
        growth = _bleed_growth(actual, netto, expected["bleed_mm"] / expected["scale"])
        if growth is not None:
            if growth < MIN_DETECTABLE_BLEED_MM:
                return _finding("page_size", "amber", "no_bleed",
                                bleed=_mm(expected["bleed_mm"]), **values)
            return _finding("page_size", "green", "with_bleed",
                            netto_w=_mm(netto[0]), netto_h=_mm(netto[1]), **values)
    allowance = float((material or {}).get("finishing_mm") or DEFAULT_FINISHING_MM)
    # Checked BEFORE the finishing branch: a small doubled file (200x100 ordered, 400x100 sent) would
    # otherwise sit inside the allowance and read as a hem.
    if _two_faces_in_one_file(actual, brutto, allowance):
        return _finding("page_size", "red", "two_up", **values)
    # Cut work has an exact bleed, so an oversize plate is a defect there — only non-cut materials
    # get the finishing reading, and an oversize is never an ERROR for them: the difference could
    # still be finishing; only UNDERSIZE is definitely wrong.
    if not (material or {}).get("cut_path"):
        if _oversize_within(actual, brutto, allowance):
            return _finding("page_size", "green", "finishing", allowance=_mm(allowance), **values)
        if _oversize(actual, brutto):
            return _finding("page_size", "amber", "oversize", allowance=_mm(allowance), **values)
    return _finding("page_size", "red", "wrong", **values)


def _close(actual, wanted):
    """Two (w, h) sizes the same within the size tolerance, in this orientation."""
    return (abs(actual[0] - wanted[0]) <= _size_tolerance_mm(wanted[0])
            and abs(actual[1] - wanted[1]) <= _size_tolerance_mm(wanted[1]))


def drawn_scale(page_mm, expected):
    """N when this page is the expected artwork drawn at 1:N instead of full size, else 1.

    Only asked of a 1:1 expectation — a template issued at 1:N already says so in its stamp. The
    material-and-size check always expects 1:1, while a big banner can only arrive at 1:N, so this
    answer is needed twice: here, for the page-size finding, and before measuring, so that
    resolution, text height and the safe ring are judged at full size as that finding tells the
    customer they were. Until 2026-09-30 only the finding asked, and a 1:10 PDF passed 300 DPI
    that prints at 30.
    """
    if expected["scale"] != 1 or not page_mm:
        return 1
    width, art_height = expected["brutto_mm"]
    actual = tuple(page_mm)
    for divisor in SCALES_RECOGNISED:
        drawn = (width / divisor, art_height / divisor)
        if _close(actual, drawn) or _close(actual[::-1], drawn):
            return divisor
    return 1


def _page_scale(facts, expected):
    """The scale the returned PAGE is drawn at, for a rule weighing page geometry — a die, a
    declared box — against the template's full-size numbers: the scale the check measured the page
    at (`measured_scale`, N for a 1:N file on the 1:1 material-and-size road), else the stamp's.

    Until 2026-09-30 the die margins ignored the scale and the TrimBox took the stamp's, so a
    correctly bled 1:10 file read as cut too tight, and on the material road as a wrong trim.
    """
    return facts.get("measured_scale") or (expected or {}).get("scale") or 1


# Below this much growth over the finished size a cut file has no bleed worth the name.
MIN_DETECTABLE_BLEED_MM = 1.0


def _bleed_growth(actual, netto, bleed):
    """The smallest per-side overshoot of the page over the finished size, when every side lies
    within the bleed window (0 .. 2 x bleed), in either orientation — else None."""
    for candidate in (actual, (actual[1], actual[0])):
        overshoot = [side - finished for side, finished in zip(candidate, netto)]
        if all(-TOLERANCE_MM <= over <= 2 * bleed + TOLERANCE_MM for over in overshoot):
            return max(0.0, min(overshoot))
    return None


def _oversize(actual, expected):
    """At least as large as expected on BOTH sides, in either orientation."""
    return (all(a >= e for a, e in zip(actual, expected))
            or (actual[0] >= expected[1] and actual[1] >= expected[0]))


def _oversize_within(actual, expected, allowance):
    """Bigger than expected on both sides by no more than `allowance`, in either orientation."""
    for candidate in (actual, (actual[1], actual[0])):
        if all(0 <= a - e <= allowance for a, e in zip(candidate, expected)):
            return True
    return False


def _two_faces_in_one_file(actual, expected, allowance):
    """HALF the page, split along either axis, is plausibly the expected size."""
    import math
    for axis in (0, 1):
        half = list(actual)
        half[axis] /= 2
        if not _oversize_within(half, expected, allowance):
            continue
        for candidate in (half, half[::-1]):
            distance = max(abs(math.log(max(a, 1e-6) / max(e, 1e-6)))
                           for a, e in zip(candidate, expected))
            if distance <= math.log(TWO_UP_MAX_FACTOR):
                return True
    return False


def check_declared_trim(facts, expected, material=None):
    """If the file declares a TrimBox, it must agree with the template's netto size.

    A declared TrimBox is the designer stating where they expect the cut, so a disagreement is a
    different failure from a resized page: the sheet may be exactly right while the trim intent is
    wrong, which is how a job comes back cut to the wrong finished size. Most files declare no boxes
    at all — that is normal, and produces no finding rather than a complaint.
    """
    boxes = facts.get("declared_boxes_mm") or {}
    trim = boxes.get("trimbox")
    if not trim:
        return None
    # A TrimBox equal to the MediaBox is the exporter's default, not the designer stating anything —
    # real customer files set every box to the page. Treating that as a declaration
    # flagged every legacy file red over information it never contained.
    media = boxes.get("mediabox")
    if media and abs(trim[0] - media[0]) <= 0.2 and abs(trim[1] - media[1]) <= 0.2:
        return None
    # Compared on the page, with the page's own tolerance, as the page size is — and SAID at full
    # size, because "rozmiar gotowy" is what the job is ordered and cut at: a 1:10 file read
    # "zgodna z rozmiarem gotowym: 100×50 mm" for a 1000 x 500 banner.
    scale = _page_scale(facts, expected)
    expected_w, expected_h = (v / scale for v in expected["netto_mm"])
    values = {"trim_w": _mm(trim[0] * scale), "trim_h": _mm(trim[1] * scale),
              "expected_w": _mm(expected["netto_mm"][0]),
              "expected_h": _mm(expected["netto_mm"][1])}
    if (abs(trim[0] - expected_w) <= _size_tolerance_mm(expected_w)
            and abs(trim[1] - expected_h) <= _size_tolerance_mm(expected_h)):
        return _finding("declared_trim", "green", "ok", **values)
    if (abs(trim[0] - expected_h) <= _size_tolerance_mm(expected_h)
            and abs(trim[1] - expected_w) <= _size_tolerance_mm(expected_w)):
        return _finding("declared_trim", "amber", "rotated", **values)
    return _finding("declared_trim", "red", "wrong", **values)


def check_page_boxes(facts, expected, material=None):
    """The visible page (CropBox) smaller than the sheet (MediaBox): a RIP may print the whole sheet.

    Said at full size, like the declared trim. Info: it is a heads-up, and a file with no CropBox, or
    one equal to the MediaBox (the exporter default), says nothing. Boxes that are not nested (a trim
    or bleed box off the sheet) are a broken export and come first, at amber.
    """
    boxes = facts.get("declared_boxes_mm") or {}
    if _boxes_not_nested(facts.get("declared_boxes_rect_mm") or {}):
        return _finding("page_boxes", "amber", "not_nested")
    media, crop = boxes.get("mediabox"), boxes.get("cropbox")
    if not media or not crop:
        return None
    if all(abs(whole - visible) <= TOLERANCE_MM for whole, visible in zip(media, crop)):
        return None
    scale = _page_scale(facts, expected)
    return _finding("page_boxes", "info", "crop_differs",
                    crop_w=_mm(crop[0] * scale), crop_h=_mm(crop[1] * scale),
                    media_w=_mm(media[0] * scale), media_h=_mm(media[1] * scale))


def _boxes_not_nested(rects):
    """A trim or bleed box past the sheet, or a trim box outside its bleed box: a broken export, the
    cut would land off the page. Rounding of a fraction of a millimetre is not a break."""
    def sticks_out(inner, outer):
        return (inner[0] < outer[0] - TOLERANCE_MM or inner[1] < outer[1] - TOLERANCE_MM
                or inner[2] > outer[2] + TOLERANCE_MM or inner[3] > outer[3] + TOLERANCE_MM)

    media, bleed, trim = rects.get("mediabox"), rects.get("bleedbox"), rects.get("trimbox")
    pairs = [(inner, outer) for inner, outer in ((trim, media), (bleed, media), (trim, bleed))
             if inner and outer]
    return any(sticks_out(inner, outer) for inner, outer in pairs)


def check_template_guides_removed(facts, expected, material=None):
    """The template's own guide lines must not survive into the artwork.

    They print. A trim line left in the file comes out as a magenta rectangle on a customer's banner,
    and it is also why the ink measurements exclude guide colours — otherwise a file full of guides
    would pass "artwork reaches the bleed" on the strength of our own lines.
    """
    present = facts.get("guides_present")
    if present is None:
        return None
    if not present:
        return _finding("template_guides", "green", "ok")
    return _finding("template_guides", "red", "present")


def check_artwork_reaches_bleed(facts, expected, material=None):
    """Artwork must run to the bleed line, or the trimmed job shows a white sliver.

    `bleed_shortfall` walks the bleed line itself (`die.bleed_shortfall`): the share of it where ink
    stops short, and the typical such gap. A shaped product's corners and a white background are not
    a shortfall there; on the page-edge scan (`blank_edges_mm`, the fallback) they were — a flag and a
    roll-up both read as hundreds of millimetres short (2026-10-31). Both are at FULL SIZE, like the
    bleed they are weighed against (`measure._ink_facts`) — at 1:10 they used to be page
    millimetres, so a 15 mm shortfall read as 1.5 mm and amber instead of red (2026-09-30).
    """
    if (material or {}).get("cut_path") and facts.get("die"):
        return None                                  # cut_margins judges this against the knife
    shortfall = facts.get("bleed_shortfall")
    blank = facts.get("blank_edges_mm")
    if shortfall:
        worst = 0.0 if shortfall["share"] <= BARE_PERIMETER_TOLERANCE else shortfall["missing_mm"]
    elif blank is None:
        return _finding("bleed_coverage", "info", "unmeasured")
    else:
        worst = max(blank)
    if worst <= TOLERANCE_MM:
        return _finding("bleed_coverage", "green", "ok")
    level = "red" if worst > expected["bleed_mm"] / 2 else "amber"
    return _finding("bleed_coverage", level, "short",
                    missing=f"{worst:.1f}", bleed=_mm(expected["bleed_mm"]))


def check_safe_area(facts, expected, material=None):
    """Nothing important outside the safe box, measured as DETAIL in the keep-out ring — a full-bleed
    background is supposed to fill that ring, so any-ink would flag every correct file."""
    if (material or {}).get("cut_path") and facts.get("die"):
        return None                                  # the die line itself sits in the ring
    intrusion = facts.get("safe_intrusion_mm")
    if intrusion is None:
        return _finding("safe_area", "info", "unmeasured")
    if intrusion <= TOLERANCE_MM:
        return _finding("safe_area", "green", "ok")
    # Per-side margins (a tunnel): the message states the largest, the one a designer most often
    # misses (owner, 2026-11-19).
    sides = [float(v) for v in (expected.get("safe_sides_mm") or {}).values() if v is not None]
    return _finding("safe_area", "amber", "intrusion",
                    regions=facts.get("safe_intrusion_regions_mm"),
                    intrusion=f"{intrusion:.1f}",
                    safe=_mm(max(sides) if sides else expected["safe_mm"]))


def check_resolution(facts, expected, material=None):
    """Resolution floor, when the MATERIAL declares one. No material rule, no finding."""
    floor = (material or {}).get("min_dpi")
    if not floor:
        return None
    measured = facts.get("min_dpi")
    if measured is None:
        return _finding("resolution", "info", "unmeasured")
    if measured >= floor:
        return _finding("resolution", "green", "ok", dpi=_mm(measured))
    # The rectangles of the placements actually below the floor, so the verdict can point at the
    # offending image instead of shrugging at the page.
    low = [p["rect_mm"] for p in (facts.get("image_placements") or [])
           if p.get("dpi") is not None and p["dpi"] < floor and p.get("rect_mm")]
    return _finding("resolution", "red", "low", regions=low or None,
                    dpi=_mm(measured), floor=_mm(floor))


# ── Structure: what the file declares about itself ───────────────────────────

def check_office_origin(facts, expected=None, material=None):
    """A PDF exported from an office application is almost never artwork.

    Magic bytes cannot catch this — a Word document saved as PDF *is* a valid PDF. The producer
    metadata is the reliable tell, and in the in-house engine it caught a real case: a letter to a
    city office sitting among the print files of an order.
    """
    if "producer" not in facts and "creator" not in facts:
        return None
    application = structure.office_producer(facts.get("producer"), facts.get("creator"))
    if not application:
        return None
    return _finding("office_origin", "red", "office", application=application.title())


def check_colour_mode(facts, expected=None, material=None):
    """RGB is a finding only for materials the shop declared CMYK.

    Nothing declared, nothing said: a fully vector file that sets its colours inline declares no
    colour space at all, and a verdict invented from that absence would be a guess (see
    `structure.py`, which states the limit rather than hiding it).
    """
    if (material or {}).get("colour") != "cmyk":
        return None
    spaces = facts.get("colour_spaces")
    if not spaces:
        return None
    rgb = structure.rgb_colour_spaces(spaces)
    if rgb:
        return _finding("colour_mode", "amber", "rgb", spaces=", ".join(rgb[:MAX_NAMES_LISTED]))
    # Before `icc`: a grey profile is a grey file, and "check the profile is CMYK" would mislead.
    if all(space in structure.GRAY_COLOUR_SPACES for space in spaces):
        return _finding("colour_mode", "info", "gray")
    if any("ICCBased" in space for space in spaces):
        return _finding("colour_mode", "info", "icc")
    return _finding("colour_mode", "green", "ok")


def check_spot_inks(facts, expected=None, material=None):
    """Extra INKS should become CMYK. Technical separations must NOT.

    Advising otherwise tells a customer to flatten their own cut path into printed artwork, and in
    the in-house corpus 69 files carry a `Cut` separation that this check used to sweep up with the
    Pantones.
    """
    spots = facts.get("spot_names")
    if not spots:
        return None
    inks = structure.ink_spots(spots)
    if not inks:
        return None
    return _finding("spot_inks", "amber", "found", inks=", ".join(inks[:MAX_NAMES_LISTED]))


def check_special_inks(facts, expected=None, material=None):
    """White ink and varnish are named as such and never sent to CMYK. Info: a shop that cannot print
    white raises it for its own materials. No green outcome — a file without them returns nothing."""
    special = facts.get("special_inks")
    if not special:
        return None
    return _finding("special_inks", "info", "found", inks=", ".join(special[:MAX_NAMES_LISTED]))


def check_palette(facts, expected=None, material=None):
    """An indexed-colour raster (a web PNG or GIF) steps visibly on a big print. Rasters only: a PDF's
    Indexed spaces are unwrapped to their base, so a PDF says nothing here."""
    if facts.get("raster_mode") not in structure.PALETTE_RASTER_MODES:
        return None
    return _finding("palette", "info", "found")


def check_registration_colour(facts, expected=None, material=None):
    """Artwork painted in "Registration" prints every ink at 100 % — a dark smear. Info: crop marks are
    legitimately in Registration, and this reads the declared colour spaces, not what is drawn where."""
    if not facts.get("uses_registration"):
        return None
    return _finding("registration_colour", "info", "found")


def check_cut_path(facts, expected=None, material=None):
    """Whether the die line is present, for materials the shop marked as cut work.

    The reliable signal is the colorant NAME. Stroke-only geometry cannot stand in for it — 88 % of
    PDFs contain stroke-only paths, so it identifies almost nothing. When the cut is drawn in plain
    black or an unnamed Pantone there is genuinely no way to tell it from artwork, and the message
    says that instead of guessing.
    """
    if not (material or {}).get("cut_path"):
        return None
    spots = facts.get("spot_names")
    if spots is None:
        return None
    # A human's pick wins over the name heuristic: the die drawn in "Pantone 806 C" IS the die once
    # the customer says so.
    chosen = facts.get("cut_spot")
    found = [chosen] if chosen and chosen in spots else ([] if chosen else structure.cut_spots(spots))
    if found:
        return _finding("cut_path", "green", "ok", cut=", ".join(found[:MAX_NAMES_LISTED]))
    return _finding("cut_path", "amber", "missing")


def check_cut_geometry(facts, expected=None, material=None):
    """What the die line IS: finished size, knife travel, contours — and two ways it can be wrong.

    Stated as information because the cutting length is the number nobody reads off a file by eye.
    A FILLED die is wrong (the knife follows an outline, and a fill prints), and an OPEN one is wrong
    (a plotter cannot close a contour the file left open).

    Said at full size — the knife cuts the job, not the page: a 1:10 file of a 990 x 490 mm die
    read "99×49 mm" and "296 mm" of cutting where the plotter travels 2.96 m (2026-09-30).
    """
    found = facts.get("die")
    if not found:
        return None
    scale = _page_scale(facts, expected)
    values = {"cut": found["colorant"], "cut_w": _mm(found["size_mm"][0] * scale),
              "cut_h": _mm(found["size_mm"][1] * scale),
              "length": _length(found["length_mm"] * scale), "contours": found["contours"]}
    if found.get("filled"):
        return _finding("cut_geometry", "amber", "filled", **values)
    if not found.get("closed", True):
        return _finding("cut_geometry", "amber", "open", **values)
    return _finding("cut_geometry", "info", "ok", **values)


def check_cut_margins(facts, expected, material=None):
    """Artwork must keep going a bleed's width OUTSIDE the die, and the die must stay on the sheet.

    Measured against the DIE, not the page — that is the point of finding it. The bounding box says
    nothing about a shaped die, so the outline itself was sampled (`die.bare_perimeter`).

    The die is page geometry and the bleed is the material's full-size number, so the gaps are
    taken to full size before they are weighed against it and printed beside it — at 1:10 a
    correctly bled file used to read "za mało pliku … z lewej 2.5 mm" against a 20 mm bleed.
    """
    found = facts.get("die")
    if not found or not facts.get("page_mm"):
        return None
    page_w, page_h = found.get("page_mm") or facts["page_mm"]
    ox, oy = found["origin_mm"]
    w, h = found["size_mm"]
    bleed = float((material or {}).get("bleed_mm") or expected.get("bleed_mm") or 0) or 3.0
    scale = _page_scale(facts, expected)
    outside = {"left": ox * scale, "top": oy * scale, "right": (page_w - ox - w) * scale,
               "bottom": (page_h - oy - h) * scale}
    off_sheet = [side for side, gap in outside.items() if gap < -0.5]
    values = {"cut": found["colorant"], "bleed": _mm(bleed)}
    if off_sheet:
        return _finding("cut_margins", "red", "off_sheet", sides=", ".join(off_sheet), **values)
    # The die closer to the page edge than a bleed: there is not enough FILE beyond the knife on
    # that side, whatever the artwork does — and the perimeter sample cannot even be taken there
    # (it lands off the page and used to come back as "unmeasured"; a 151 x 101 mm page around a
    # 150 x 100 die, 2026-09-03).
    tight = [f"{SIDE_NAMES_PL[side]} {gap:.1f} mm" for side, gap in outside.items()
             if gap < bleed - TOLERANCE_MM]
    if tight:
        return _finding("cut_margins", "amber", "tight", sides=", ".join(tight), **values)
    bare = found.get("bare_perimeter")
    if bare is None:
        return _finding("cut_margins", "info", "unmeasured", **values)
    if bare > BARE_PERIMETER_TOLERANCE:
        return _finding("cut_margins", "amber", "bare", share=f"{bare:.0%}", **values)
    return _finding("cut_margins", "green", "ok", **values)


SIDE_NAMES_PL = {"left": "z lewej", "top": "u góry", "right": "z prawej", "bottom": "u dołu"}
# How much of the die's perimeter may sample as bare paper before it is worth saying so: the
# outline is sampled on a pixel grid against a stroke of real width, so a few per cent land light.
BARE_PERIMETER_TOLERANCE = 0.06


def _length(length_mm):
    return f"{length_mm / 1000:.2f} m" if length_mm >= 1000 else f"{length_mm:.0f} mm"


def check_raster_flattened(facts, expected=None, material=None):
    """A raster must arrive flattened: an alpha channel or extra samples mean layers or masks
    survived the export, and the RIP will decide for the customer how to flatten them."""
    alpha = facts.get("raster_alpha")
    if alpha is None:
        return None
    if alpha:
        return _finding("raster_flat", "amber", "layers", mode=facts.get("raster_mode") or "")
    return _finding("raster_flat", "green", "ok")


def check_fonts_converted(facts, expected=None, material=None):
    """Live text means the text was not converted to curves.

    The inverse of the usual preflight question: not "is the font embedded" but "is there text at
    all". Fires on 35.5 % of real PDFs in the in-house corpus.

    A `/Font` resource alone is not enough, and this tool of all tools has to get that right: its own
    templates are drawn by reportlab, which registers Helvetica whether anything is typed or not. So
    the trigger is a text-showing operator, and the font names are only used to say WHICH.
    """
    fonts = facts.get("fonts")
    if fonts is None:
        return None
    if not fonts or not facts.get("shows_text"):
        return _finding("fonts", "green", "ok")
    # A font missing from the file is the sharper warning (the substitute is certain), so it wins.
    not_embedded = facts.get("fonts_not_embedded")
    outcome, named = ("not_embedded", not_embedded) if not_embedded else ("present", fonts)
    # The subset prefix (`AAAAAA+`) is how the FILE names a font, not how a human does.
    readable = [name.split("+")[-1] for name in named[:MAX_NAMES_LISTED]]
    return _finding("fonts", "amber", outcome, fonts=", ".join(readable))


def check_overprint(facts, expected=None, material=None):
    """Overprint left on can drop an element or shift a colour, and it is almost never intended."""
    if not facts.get("overprint"):
        return None
    return _finding("overprint", "amber", "on")


def check_page_count(facts, expected=None, material=None):
    """Single-page files only — except cut work, where the die line is a separate page by design."""
    pages = facts.get("pages")
    if not pages or pages <= 1:
        return None
    if (material or {}).get("cut_path"):
        return _finding("page_count", "info", "cut_work", pages=pages)
    return _finding("page_count", "amber", "many", pages=pages)


def check_text_height(facts, expected, material=None):
    """Lettering below the floor is unreadable from where a large-format print is seen.

    Only LIVE text is measured — see `measure._text_min_height_mm`. Text converted to curves is
    artwork, and the fonts rule already asks for exactly that conversion, so the two never fight:
    this one speaks while the text is still text, the other one asks to make it not so.
    """
    smallest = facts.get("text_min_height_mm")
    if smallest is None:
        return None
    floor = float((material or {}).get("min_text_mm") or DEFAULT_MIN_TEXT_MM)
    if smallest >= floor:
        return _finding("text_height", "green", "ok", smallest=f"{smallest:.1f}")
    return _finding("text_height", "amber", "small", smallest=f"{smallest:.1f}", floor=_mm(floor))


def check_split_required(facts, expected, material=None):
    """Too wide for the roll both ways round, the job is panelled: printed in strips and welded.

    Asked of `item.panel_count`, the same test the generator's `panelled` notice uses, so a template
    and the check of what comes back cannot disagree about which job is welded. Fitting the roll one
    way round says nothing, here as there.
    """
    width, height = expected["netto_mm"]
    panels = item.panel_count(material, width, height)
    if panels <= 1:
        return None
    return _finding("split", "amber", "required", netto_w=_mm(width), netto_h=_mm(height),
                    panels=panels, roll=_mm(material["max_width_mm"]))


def check_named_size(facts, expected, material=None):
    """The size in the file's NAME against the finished size the file is judged at.

    A name is the designer stating what they think they made. When it disagrees with the template or
    the size the customer typed, one of the two is wrong, and only a human knows which — so this is
    information with both numbers, never a verdict.
    """
    from . import named_size
    named = facts.get("named_size_mm")
    if not named:
        return None
    netto = expected["netto_mm"]
    named = named_size.reconcile(tuple(named), facts.get("named_unit_stated", True), netto)
    values = {"named_w": _mm(named[0]), "named_h": _mm(named[1]),
              "netto_w": _mm(netto[0]), "netto_h": _mm(netto[1])}
    if named_size.same_size(named, netto):
        return _finding("named_size", "green", "ok", **values)
    return _finding("named_size", "info", "differs", **values)


def check_filename(facts, expected=None, material=None):
    """The two naming habits that travel badly through a file server and a RIP.

    A name with both problems reports only the diacritics: the advice is identical, and `ł` is the
    one with a history of arriving mangled.
    """
    if facts.get("has_diacritics"):
        return _finding("filename", "amber", "diacritics")
    if facts.get("extra_dots"):
        return _finding("filename", "amber", "dots")
    if facts.get("has_spaces"):
        return _finding("filename", "info", "spaces")
    return None


def check_extension(facts, expected=None, material=None):
    """The extension must match what the bytes are: the shop's RIP and hot folders go by the extension.
    Amber: deterministic, and the file is certainly mislabelled."""
    content = facts.get("content_format")
    extension = facts.get("extension")
    if not content or not extension:
        return None
    if extension in structure.extensions_for(content):
        return None
    return _finding("extension", "amber", "mismatch", extension=extension, format=content)


def _listed(names):
    return ", ".join(names[:MAX_NAMES_LISTED])


def check_layers(facts, expected=None, material=None):
    """A hidden layer may still print on a RIP that ignores layer states; a layer excluded from
    printing means the preview shows what the print will not. A clean file returns nothing."""
    if facts.get("layers_hidden"):
        return _finding("layers", "amber", "hidden", layers=_listed(facts["layers_hidden"]))
    if facts.get("layers_non_printing"):
        return _finding("layers", "amber", "non_printing",
                        layers=_listed(facts["layers_non_printing"]))
    return None


def check_encryption(facts, expected=None, material=None):
    """An owner-password file opens everywhere, but some RIPs refuse it or print it small. (A file
    that needs a USER password never gets here: it cannot be opened.)"""
    if facts.get("encryption") == "restricted":
        return _finding("encryption", "amber", "restricted")
    if facts.get("encryption") == "on":
        return _finding("encryption", "info", "on")
    return None


def check_orientation(facts, expected=None, material=None):
    """Upright on screen only because of a rotation flag that not every RIP applies. The measuring
    already follows the flag (`raster.py` for EXIF, `identify.upright` for `/Rotate`, plan section
    2.4); this says it out loud because a RIP may not."""
    degrees = facts.get("page_rotate")
    if degrees:
        return _finding("orientation", "info", "pdf_rotate", degrees=degrees)
    if facts.get("exif_orientation") in structure.EXIF_TURNED_ORIENTATIONS:
        return _finding("orientation", "amber", "exif")
    return None


def check_annotations(facts, expected=None, material=None):
    """Comments, stamps and form fields show in Acrobat; RIPs usually skip them."""
    if not facts.get("annotations_found"):
        return None
    return _finding("annotations", "info", "found")


def check_transparency(facts, expected=None, material=None):
    """The file declares see-through effects: the usual suspect when a print differs from the screen
    on an older RIP. Declared, not drawn — like overprint."""
    if not facts.get("transparency"):
        return None
    return _finding("transparency", "info", "found")


def check_pdf_version(facts, expected=None, material=None):
    """PDF 2.0 is new enough that an older RIP may refuse it."""
    version = facts.get("pdf_version")
    if not version or int(version.split(".")[0]) < 2:
        return None
    return _finding("pdf_version", "info", "v2", version=version)


def check_output_intent(facts, expected=None, material=None):
    """Which print condition the designer prepared for — a fact with no failure, said so the operator
    knows before a colour surprise."""
    condition = facts.get("output_intent")
    if not condition:
        return None
    return _finding("output_intent", "info", "declared", condition=condition)


def check_bit_depth(facts, expected=None, material=None):
    """16 bits per channel doubles the file for no gain in print."""
    if not facts.get("sixteen_bit"):
        return None
    return _finding("bit_depth", "info", "sixteen")


RULES = (check_page_size, check_declared_trim, check_page_boxes, check_template_guides_removed,
         check_artwork_reaches_bleed, check_safe_area, check_resolution,
         check_office_origin, check_colour_mode, check_spot_inks, check_special_inks,
         check_palette, check_registration_colour, check_cut_path,
         check_cut_geometry, check_cut_margins,
         check_raster_flattened, check_fonts_converted, check_overprint, check_page_count,
         check_text_height, check_split_required, check_named_size, check_filename,
         check_extension, check_layers, check_encryption, check_orientation, check_annotations,
         check_transparency, check_pdf_version, check_output_intent, check_bit_depth)

# Every rule a shop can silence or re-grade, in the order the rules run, mapped to the message code
# that best DESCRIBES it — the sentence a customer would get when the rule fires.
#
# Both halves are explicit on purpose. The id is what a shop's saved severities are keyed on, so
# renaming a function must not silently reset them; and the label code is chosen rather than guessed
# from the message list, because "the first message for this rule" picked "TrimBox is rotated" to
# describe the rule that catches a wrong trim size.
RULE_LABELS = {
    "page_size": "check.page_size.wrong",
    "declared_trim": "check.declared_trim.wrong",
    "page_boxes": "check.page_boxes.crop_differs",
    "template_guides": "check.template_guides.present",
    "bleed_coverage": "check.bleed_coverage.short",
    "safe_area": "check.safe_area.intrusion",
    "resolution": "check.resolution.low",
    "office_origin": "check.office_origin.office",
    "colour_mode": "check.colour_mode.rgb",
    "spot_inks": "check.spot_inks.found",
    "special_inks": "check.special_inks.found",
    "palette": "check.palette.found",
    "registration_colour": "check.registration_colour.found",
    "cut_path": "check.cut_path.missing",
    "cut_geometry": "check.cut_geometry.filled",
    "cut_margins": "check.cut_margins.bare",
    "raster_flat": "check.raster_flat.layers",
    "fonts": "check.fonts.present",
    "overprint": "check.overprint.on",
    "page_count": "check.page_count.many",
    "text_height": "check.text_height.small",
    "split": "check.split.required",
    "named_size": "check.named_size.differs",
    "filename": "check.filename.diacritics",
    "extension": "check.extension.mismatch",
    "layers": "check.layers.hidden",
    "encryption": "check.encryption.restricted",
    "orientation": "check.orientation.exif",
    "annotations": "check.annotations.found",
    "transparency": "check.transparency.found",
    "pdf_version": "check.pdf_version.v2",
    "output_intent": "check.output_intent.declared",
    "bit_depth": "check.bit_depth.sixteen",
}
RULE_IDS = tuple(RULE_LABELS)

# The heading each rule sits under in the admin panel. Kept in code beside the labels so a new rule
# has to pick one (a test fails otherwise); the Polish headings themselves live in admin.html.
#   size    measured at the finished size, so resolution and text height are here too
#   colour  inks and colour modes
#   file    what the PDF declares about itself (also fires on TIFF/JPG/PNG: raster_flat)
#   name    what the file's NAME says
RULE_GROUPS = {
    "page_size": "size", "declared_trim": "size", "bleed_coverage": "size", "safe_area": "size",
    "resolution": "size", "cut_path": "size", "cut_geometry": "size", "cut_margins": "size",
    "text_height": "size", "split": "size", "page_boxes": "size",
    "colour_mode": "colour", "spot_inks": "colour", "special_inks": "colour", "overprint": "colour",
    "palette": "colour", "registration_colour": "colour",
    "template_guides": "file", "office_origin": "file", "raster_flat": "file", "fonts": "file",
    "page_count": "file",
    "filename": "name", "named_size": "name", "extension": "name",
    "layers": "file", "encryption": "file", "orientation": "file", "annotations": "file",
    "pdf_version": "file", "bit_depth": "file", "transparency": "colour", "output_intent": "colour",
}

# Outcomes that only TELL — a die's size, "scaled 1:N", "could not measure" — and are never a
# problem. An override at any scope can hide them ("off") but not re-grade them: raising the die
# rule to red must not turn "Wykrojnik 50×50 mm" red. Decided 2026-11-19.
NEUTRAL_CODES = frozenset({
    "check.page_size.scaled", "check.cut_geometry.ok", "check.page_count.cut_work",
    "check.bleed_coverage.unmeasured", "check.safe_area.unmeasured",
    "check.resolution.unmeasured", "check.cut_margins.unmeasured",
})


def run(facts, expected, material=None, levels=None, wording=None):
    """Every rule that applies, worst first, with the shop's severities and wording applied.

    `levels` is `{rule_id: "off"|"info"|"amber"|"red"}` — the shop's judgement, laid over by the
    material's own (`materials.effective_levels`), which replaces the rule's own for anything that is
    not a pass. A pass is never re-graded: a shop asking for "fonts: red" wants a file WITH fonts
    flagged red, not a clean file called broken. Neither is a neutral info line (`NEUTRAL_CODES`).
    """
    levels = levels or {}
    findings = []
    for rule in RULES:
        try:
            finding = rule(facts, expected, material)
        except Exception as error:                  # noqa: BLE001 — one broken rule is not a verdict
            finding = {"id": getattr(rule, "__name__", "rule"), "level": "info",
                       "code": "check.rule.failed", "values": {"error": str(error)[:120]}}
        if not finding:
            continue
        override = levels.get(finding["id"])
        if override == "off":
            continue
        if override and finding["level"] != "green" and finding["code"] not in NEUTRAL_CODES:
            finding["level"] = override
        findings.append(_worded(finding, wording))
    return sorted(findings, key=lambda f: LEVEL_ORDER.get(f["level"], 2))


def _worded(finding, wording):
    """Attach the sentences for a finding's code, from the shop's wording or the defaults."""
    finding["title"] = messages.render(finding["code"], finding["values"], wording)
    finding["detail"] = messages.render_optional(f"{finding['code']}.detail",
                                                 finding["values"], wording) or ""
    finding["fix"] = messages.render_optional(f"{finding['code']}.fix",
                                              finding["values"], wording) or ""
    return finding


def summarise(findings, wording=None):
    """One line a customer can read, in the shape the in-house tool already proved useful."""
    for level, code in (("red", "summary.errors"), ("amber", "summary.warnings")):
        hits = [f for f in findings if f["level"] == level]
        if hits:
            return messages.render(code, {"count": len(hits),
                                          "titles": "; ".join(f["title"] for f in hits)},
                                   wording)
    return messages.render("summary.ok", {}, wording)
