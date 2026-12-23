"""Phase 2: measure what the ink rules need, by rendering the page.

The numbers, every one AT FULL SIZE — what the job measures once printed, whatever scale the page
was drawn at — so a rule compares them with the material's bleed and safe margin as they stand:

    blank_edges_mm     untouched paper on each side — how far the design stops short of the bleed
    safe_intrusion_mm  how far ink reaches into the keep-out ring outside the safe box
    min_dpi            effective resolution of the artwork, from the placements
    text_min_height_mm the smallest live glyph on the page (None when there is no text)

GEOMETRY is the exception, and stays in page millimetres: the intrusion regions, the image
rectangles and the die are drawn on the page by the overlay, so they keep the page's own frame.

Rendering is pypdfium2 (Apache-2.0 / BSD-3), so the measurement layer adds no copyleft dependency.

Resolution is the one number here that is NOT measured off pixels: it comes from the placement
transforms, which `structure.py` walks. Rendering cannot answer it — a page rasterised at 2 px/mm
tells you nothing about the resolution of the image placed on it.

⚠️ THE CONFOUNDER, and why this file is more careful than it looks: our own template guides are ink
too. A customer who leaves the magenta trim line in their export would otherwise measure as "artwork
reaches the edge" and pass a check they should fail.

Colour is the WRONG way to exclude them — measured, not assumed: a 0.75 pt line rendered at 2 px/mm is
about half a pixel, so almost every guide pixel is an antialiased blend matching neither the guide
colour nor paper.

Nor is "is there any ink in this row" enough, which is the trap the first version fell into: a guide
RECTANGLE has vertical sides, so every single row contains ink and a blank template measured exactly
like full-bleed artwork. What separates them is COVERAGE — a guide's vertical sides ink about 0.1 % of
a row, its horizontal line inks one row at 100 %, and real artwork inks most of a row across many
rows. So an edge counts as reached only when a row is inked across most of its width AND stays that
way for a run of rows. Guides are then found by the opposite signature: one well-covered row at an
inset the stamp already told us, with clean paper either side.

The safe area is not measured as "ink in the ring" either, and that was the second conceptual error: a
full-bleed background is SUPPOSED to fill the ring, so any-ink flagged every correct file. The rule is
about type and logos, so what is measured is DETAIL — local contrast — because flat colour has almost
none and lettering has a lot.
"""
from . import PDFIUM_LOCK, die, raster, structure

# Render fine enough that a millimetre is two pixels, which is well under any tolerance we judge on,
# and coarse enough that a 5 m banner stays a sane raster.
TARGET_PX_PER_MM = 2.0
MAX_RENDER_PX = 4000

# Lighter than this on every channel is paper, not artwork. Generous on purpose: a pale tint that
# reaches the edge IS artwork reaching the edge.
PAPER_MIN_CHANNEL = 250

# An edge counts as reached only when this much ink runs consecutively inward...
SOLID_RUN_MM = 2.0
# ...and only rows inked across at least this share of their length count at all. A guide rectangle's
# vertical sides ink roughly 0.1 % of every row; real artwork covers most of it.
MIN_ROW_COVERAGE = 0.55
# How far a template's bleed line may be moved to meet artwork drawn on someone else's page, at full
# size. The one measured case was 24 mm (2026-10-31); further than this is a different product.
LOCATE_MAX_SHIFT_MM = 50.0
# Inside a shaped template's bleed outline, this much past the bleed is still the artwork's own edge
# (antialiasing, a file that bleeds a little less than asked) rather than content in the keep-out ring.
SILHOUETTE_BAND_MM = 3.0
# A guide is one well-covered line with clean paper either side; how far either side we look.
GUIDE_CLEARANCE_MM = 1.5
# Local contrast above this counts as DETAIL — lettering, edges, a logo — rather than flat colour.
DETAIL_CONTRAST = 34
# The intrusion map is judged in tiles this big. Chunky on purpose: the regions exist to be PAINTED
# on a preview or a 3D model, and forty confetti rectangles say less than three honest blocks.
REGION_TILE_MM = 10.0
# A tile counts as intruding when this share of it is detail — same calibration idea as the band
# threshold below it: photographic texture sits well under it, lettering sits well over.
REGION_TILE_DETAIL_SHARE = 0.06


def _render(pdf_bytes, page_index, artwork_height_mm=None, target_px_per_mm=TARGET_PX_PER_MM):
    """(numpy RGB array, pixels-per-mm). The spec strip is cropped off before anything is measured,
    because page furniture is not artwork and would read as ink at the bottom edge."""
    import numpy
    import pypdfium2 as pdfium

    with PDFIUM_LOCK:
        document = pdfium.PdfDocument(pdf_bytes)
        try:
            page = document[page_index]
            width_pt, height_pt = page.get_size()
            width_mm = width_pt * 25.4 / 72
            scale_px_per_mm = min(target_px_per_mm, MAX_RENDER_PX / max(width_mm, 1))
            image = page.render(scale=scale_px_per_mm * 25.4 / 72).to_pil().convert("RGB")
        finally:
            document.close()

    array = numpy.asarray(image)
    if artwork_height_mm:
        # The strip sits at the BOTTOM of the page, which is the TOP of nothing in image space —
        # image row 0 is the page top, so the artwork occupies the first `artwork_height_mm`.
        keep_rows = int(round(artwork_height_mm * scale_px_per_mm))
        if 0 < keep_rows < array.shape[0]:
            array = array[:keep_rows, :, :]
    return array, scale_px_per_mm


def _ink(array):
    """Boolean mask of anything darker than paper on any channel."""
    return (array < PAPER_MIN_CHANNEL).any(axis=2)


def _covered(ink, axis):
    """Per-row (or per-column) flags: True where ink covers at least MIN_ROW_COVERAGE of the line."""
    return ink.mean(axis=axis) >= MIN_ROW_COVERAGE


def _detail_mask(array):
    """Where the image has local contrast — the signature of type and logos rather than flat fill."""
    import numpy

    grey = array.astype(numpy.int16).mean(axis=2)
    vertical = numpy.abs(numpy.diff(grey, axis=0, prepend=grey[:1, :]))
    horizontal = numpy.abs(numpy.diff(grey, axis=1, prepend=grey[:, :1]))
    return numpy.maximum(vertical, horizontal) >= DETAIL_CONTRAST


def _first_solid_run(flags, run_length):
    """Index of the first position where `run_length` consecutive entries are True, or None.

    This is what separates artwork from a hairline: a 0.75 pt guide cannot produce two millimetres of
    consecutive inked rows, and real artwork reaching an edge always does.
    """
    import numpy

    if run_length <= 1:
        hits = numpy.flatnonzero(flags)
        return int(hits[0]) if hits.size else None
    window = numpy.convolve(flags.astype(numpy.int16), numpy.ones(run_length, dtype=numpy.int16),
                            mode="valid")
    hits = numpy.flatnonzero(window >= run_length)
    return int(hits[0]) if hits.size else None


def _looks_like_a_guide(flags, inset_px, clearance_px):
    """True when there is a thin inked line at `inset_px` with clean paper on both sides of it.

    The paper outside the line is looked for no nearer the edge than pixel 1, because pixel 0 is
    where our own brutto guide is drawn. At 1:10 a 20 mm bleed is 2 page-mm, four pixels, so the
    clearance reached the brutto line and read it as a design beside the netto guide — a bare 1:10
    template measured as guide-free (2026-09-30).
    """
    if inset_px <= 0 or inset_px >= len(flags):
        return False
    near = flags[max(0, inset_px - 1):inset_px + 2]
    if not near.any():
        return False
    before = flags[max(1, inset_px - 1 - clearance_px):max(1, inset_px - 1)]
    after = flags[inset_px + 2:inset_px + 2 + clearance_px]
    # A line with paper on both sides is furniture; a line with ink beside it is part of a design.
    return not before.any() and not after.any()


def measure(pdf_bytes, expected, page_index=0, cut_spot=None, template_lines=None, locate_template_lines=False,
            text_pdf=None):
    """Everything the ink rules need, or Nones with a reason when it cannot be measured.

    `expected` is the stamped geometry, so the measurement knows where the boxes were without
    inferring anything from the file itself. `cut_spot` is the colorant a human named as the knife.
    `template_lines` is the template's own {"bleed", "safe"} outlines (`from_template.template_lines_mm`)
    — a shaped product's bleed is not the page edge, nor its safe area a rectangle.
    `locate_template_lines`: the file was not drawn on our page, so the lines are first moved onto the
    artwork (`die.located_offset`).
    `text_pdf`: the file as sent, when `pdf_bytes` is its `identify.upright` copy — pdfium's glyph
    boxes are axis-aligned in the content frame, so on that copy of a quarter-turned page a glyph's box
    height is its width.
    """
    scale = expected.get("scale", 1) or 1
    artwork_height_mm = expected["brutto_mm"][1] / scale
    data = _bytes(pdf_bytes)
    if raster.is_raster(data):
        return _measure_raster(data, expected, page_index, template_lines, locate_template_lines)
    try:
        array, px_per_mm = _render(data, page_index, artwork_height_mm)
    except Exception as error:                       # noqa: BLE001 — unmeasurable is an ANSWER
        return _unmeasurable(error)

    facts = _ink_facts(array, px_per_mm, expected, template_lines, locate_template_lines)
    if facts.get("min_dpi", "unset") != "unset":
        return facts                                 # the blank page: nothing more to read
    placements = structure.placed_images(data, page_index)
    facts["min_dpi"] = _full_size_dpi(structure.min_significant_dpi(placements), scale)
    # Every placement big enough to judge by, WITH its rectangle — so a low-resolution verdict can
    # point at the image instead of shrugging at the whole page. The rectangle stays in page
    # millimetres, which is what the overlay draws on; only the resolution is taken to full size.
    facts["image_placements"] = [
        {"rect_mm": p.get("rect_mm"), "dpi": _full_size_dpi(p["dpi"], scale),
         "placed_mm": list(p["placed_mm"])}
        for p in structure.significant_placements(placements) if p.get("rect_mm")]
    facts["text_min_height_mm"] = _text_min_height_mm(text_pdf or data, page_index, scale)
    # The die, when the file draws one in a cut colorant: its geometry, and the share of its
    # perimeter with bare paper a bleed's width outside — sampled on the same render, or on a finer
    # one when the bleed is too few of its pixels (`_sampling_render`).
    facts["die"] = die.geometry(data, page_index, cut_spot)
    if facts["die"]:
        # A bleed's width outside the knife, on the page: floored at 1 mm of the JOB (a bleed of 0
        # would sample the knife itself), not 1 mm of page — at 1:10 that was 10 mm, past a 5 mm
        # bleed and off the sheet, and a correctly bled file came back unmeasured (2026-09-30).
        sample_mm = max(expected["bleed_mm"], 1.0) / scale
        sample_array, sample_px_per_mm = _sampling_render(
            data, page_index, artwork_height_mm, array, px_per_mm, sample_mm)
        facts["die"]["bare_perimeter"] = die.bare_perimeter(
            sample_array, sample_px_per_mm, facts["die"]["polylines"], sample_mm,
            PAPER_MIN_CHANNEL)
        # The outline itself goes to the page (the overlay draws the knife, not a rectangle);
        # thinned so a curvy die does not ship thousands of points.
        facts["die"]["outline_mm"] = [_thin(line) for line in facts["die"]["polylines"]]
        del facts["die"]["polylines"]                # full geometry was for the rules
    return facts


def _sampling_render(data, page_index, artwork_height_mm, array, px_per_mm, sample_mm):
    """The render to sample the die's surroundings on: the one in hand, or a finer one when a
    bleed's width outside the knife is under `die.MIN_SAMPLE_STEP_PX` pixels on it.

    Nearer than that the sample reads the stroke's own antialiasing, so the die pushes it out to
    that many pixels — and a small bleed at 1:N (5 mm at 1:10 is one pixel at 2 px/mm) was pushed
    past the page edge. Finer, within the main render's pixel budget on the page's longest side;
    past that budget the coarse render stands, and an unmeasured die says so honestly.
    """
    height_px, width_px = array.shape[:2]
    longest_mm = max(width_px, height_px) / px_per_mm
    finer = min(die.MIN_SAMPLE_STEP_PX / sample_mm, MAX_RENDER_PX / max(longest_mm, 1))
    if finer <= px_per_mm:
        return array, px_per_mm
    try:
        return _render(data, page_index, artwork_height_mm, target_px_per_mm=finer)
    except Exception:                                # noqa: BLE001 — the coarse render still answers
        return array, px_per_mm


OUTLINE_POINTS_MAX = 400


def _thin(points):
    stride = max(1, -(-len(points) // OUTLINE_POINTS_MAX))
    kept = list(points[::stride])
    if kept[-1] != points[-1]:
        kept.append(points[-1])
    return [[round(x, 2), round(y, 2)] for x, y in kept]


def _full_size_dpi(dpi, scale):
    """A resolution read off the page, at the size the job prints — like every other number here.

    A page drawn at 1:10 prints ten times larger, so an image at 300 DPI on the page is 30 DPI on
    the banner. The raster path always divided; the PDF path did not, and passed 1:10 files at ten
    times their real resolution (2026-09-30).
    """
    if dpi is None or (scale or 1) == 1:
        return dpi
    return round(dpi / scale, 1)


def _unmeasurable(error):
    return {"blank_edges_mm": None, "safe_intrusion_mm": None, "min_dpi": None,
            "guides_present": None, "reason": f"{type(error).__name__}: {error}"[:140]}


def _measure_raster(data, expected, page_index, template_lines=None, locate_template_lines=False):
    """A flat raster IS the artwork: its pixels map onto the declared brutto box exactly, so the
    ink maths are the same and the resolution is pixels over the declared size. No guides (we did
    not issue this page), no live text, one placement — the whole image."""
    scale = expected.get("scale", 1) or 1
    artwork_mm = (expected["brutto_mm"][0] / scale, expected["brutto_mm"][1] / scale)
    try:
        array, px_per_mm, dpi = raster.render_array(data, page_index, artwork_mm,
                                                    TARGET_PX_PER_MM, MAX_RENDER_PX)
    except Exception as error:                       # noqa: BLE001 — unmeasurable is an ANSWER
        return _unmeasurable(error)
    facts = _ink_facts(array, px_per_mm, expected, template_lines, locate_template_lines)
    facts["guides_present"] = None
    facts["min_dpi"] = _full_size_dpi(dpi, scale)
    facts["image_placements"] = [{"rect_mm": [0, 0, round(artwork_mm[0], 1), round(artwork_mm[1], 1)],
                                  "dpi": facts["min_dpi"], "placed_mm": list(artwork_mm)}]
    facts["text_min_height_mm"] = None
    return facts


def _ink_facts(array, px_per_mm, expected, template_lines=None, locate_template_lines=False):
    """Guides, blank edges and safe-area intrusion off a rendered RGB array.

    Measured in page pixels, REPORTED at full size: `expected["scale"]` is the scale the page was
    measured at, which for a 1:N file checked against a 1:1 material-and-size expectation is N, not
    the stamped 1. The blank edges were page millimetres until 2026-09-30, compared against a
    full-size bleed and brutto — a 1:10 bare template read as artwork 52 mm short of the bleed.
    """
    scale = expected.get("scale", 1) or 1
    ink = _ink(array)
    height_px, width_px = ink.shape
    run_px = max(2, int(round(SOLID_RUN_MM * px_per_mm)))
    clearance_px = max(1, int(round(GUIDE_CLEARANCE_MM * px_per_mm)))
    rows_inked = _covered(ink, axis=1)
    columns_inked = _covered(ink, axis=0)

    # Guides sit at the netto inset — a thin line with paper either side of it.
    netto_inset_px = int(round((expected["bleed_mm"] / scale) * px_per_mm))
    facts = {"reason": "",
             "guides_present": bool(
                 _looks_like_a_guide(rows_inked, netto_inset_px, clearance_px)
                 or _looks_like_a_guide(columns_inked, netto_inset_px, clearance_px))}

    if not ink.any():
        # A page with no artwork at all: every edge is blank by the full artwork depth.
        facts["blank_edges_mm"] = (width_px / px_per_mm / 2 * scale,) * 4
        facts["safe_intrusion_mm"] = 0.0
        facts["min_dpi"] = None                      # the caller reads this as "stop here"
        return facts

    # Each edge: how far in before a SOLID run of artwork starts. None means no solid artwork at all
    # from that side, which is reported as the full half-depth rather than pretended to be zero.
    half_width_mm = width_px / px_per_mm / 2
    half_height_mm = height_px / px_per_mm / 2

    def inward(flags, limit_mm):
        found = _first_solid_run(flags, run_px)
        return limit_mm if found is None else found / px_per_mm

    facts["blank_edges_mm"] = tuple(edge * scale for edge in (
        inward(columns_inked, half_width_mm),
        inward(rows_inked, half_height_mm),
        inward(columns_inked[::-1], half_width_mm),
        inward(rows_inked[::-1], half_height_mm)))
    page_w_mm, page_h_mm = width_px / px_per_mm, height_px / px_per_mm
    if template_lines and locate_template_lines:
        dx, dy = die.located_offset(array, px_per_mm, template_lines["bleed"], LOCATE_MAX_SHIFT_MM / scale,
                                    PAPER_MIN_CHANNEL)
        template_lines = {role: [[(x + dx, y + dy) for x, y in polyline] for polyline in polylines]
                          for role, polylines in template_lines.items()}
        facts["bleed_line_offset_mm"] = (round(dx * scale, 1), round(dy * scale, 1))
    detail = _detail_mask(array)
    if template_lines and template_lines.get("safe"):
        regions, worst = _shaped_intrusion_regions(detail, px_per_mm, template_lines, expected)
    else:
        regions, worst = _intrusion_regions(detail, px_per_mm, expected)
    # The depth goes to full size with the other numbers; the regions stay where the overlay
    # paints them, on the page.
    facts["safe_intrusion_mm"] = round(worst * scale, 2)
    facts["safe_intrusion_regions_mm"] = regions
    found = die.bleed_shortfall(
        array, px_per_mm,
        (template_lines or {}).get("bleed")
        or [[(0.0, 0.0), (page_w_mm, 0.0), (page_w_mm, page_h_mm), (0.0, page_h_mm)]],
        (expected["bleed_mm"] + expected["safe_mm"]) / scale, PAPER_MIN_CHANNEL)
    facts["bleed_shortfall"] = ({"share": found[0], "missing_mm": round(found[1] * scale, 1)}
                               if found else None)
    return facts


# A glyph box thinner than this is a space, a dot leader or a degenerate char; not a letter to judge.
MIN_GLYPH_PT = 0.5
# Enough characters to cover any real design; a novel pasted into a banner is not the case here.
MAX_CHARS_MEASURED = 20000


def _text_min_height_mm(pdf_bytes, page_index, scale):
    """The smallest live glyph on the page in millimetres AT FULL SIZE, or None with no live text.

    Read from pdfium's text page, so it only sees text that is still text — lettering converted to
    curves is artwork, and its legibility is the designer's call, not a rule's.
    """
    import pypdfium2 as pdfium

    with PDFIUM_LOCK:
        document = pdfium.PdfDocument(pdf_bytes)
        try:
            textpage = document[page_index].get_textpage()
            try:
                smallest_pt = None
                for index in range(min(textpage.count_chars(), MAX_CHARS_MEASURED)):
                    left, bottom, right, top = textpage.get_charbox(index)
                    height_pt = top - bottom
                    if height_pt < MIN_GLYPH_PT or right - left < MIN_GLYPH_PT:
                        continue
                    smallest_pt = height_pt if smallest_pt is None else min(smallest_pt, height_pt)
            finally:
                textpage.close()
        except Exception:                            # noqa: BLE001 — unmeasurable text = no finding
            return None
        finally:
            document.close()
    if smallest_pt is None:
        return None
    return round(smallest_pt * 25.4 / 72 * (scale or 1), 2)


def _ring_depths_mm(expected):
    """The keep-out depth per side, from the artwork edge inward: bleed + that side's safe inset.

    Per side, which is what the 2026-08-25 per-side margins promised and this module deferred:
    a Vento Regular's 140 mm tunnel side is now measured at 140 mm, not at the 30 mm of its
    narrowest neighbour. One shared number still works — all four come out equal.
    """
    scale = expected.get("scale", 1) or 1
    sides = expected.get("safe_sides_mm") or {}
    return {side: (expected["bleed_mm"] + float(sides.get(side, expected["safe_mm"]))) / scale
            for side in ("left", "top", "right", "bottom")}


def _intrusion_regions(detail, px_per_mm, expected):
    """(regions, worst_intrusion_mm): WHERE detail sits in the keep-out ring, and how deep.

    Regions are [x, y, w, h] in artwork millimetres, top-left frame — the same frame the raster,
    the overlay and the 3D model use. The scalar verdict is derived FROM the regions (the deepest
    reach past the safe boundary), so there is one detector, not a band detector for the verdict
    and a tile detector for the picture.

    Tiles rather than connected components on purpose: these rectangles exist to be painted, and a
    logo dissolving into forty confetti boxes reads worse than one honest block. Adjacent marked
    tiles merge row-wise, then equal row-runs merge vertically.
    """
    height_px, width_px = detail.shape
    depths = _ring_depths_mm(expected)
    ring_px = {side: int(round(mm * px_per_mm)) for side, mm in depths.items()}
    if max(ring_px.values()) <= 0:
        return [], 0.0
    if ring_px["left"] + ring_px["right"] >= width_px             or ring_px["top"] + ring_px["bottom"] >= height_px:
        return [], 0.0

    # Detail INSIDE the ring only. The safe interior is blanked so a busy design centre never leaks
    # into a tile that merely straddles the boundary.
    ring_detail = detail.copy()
    ring_detail[ring_px["top"]:height_px - ring_px["bottom"],
                ring_px["left"]:width_px - ring_px["right"]] = False

    regions = _regions_mm(ring_detail, px_per_mm)
    if not regions:
        return [], 0.0

    # The verdict: the deepest reach past the safe boundary, over every region and every side it
    # touches. Same meaning the band scan had — distance from the detail to the ring's inner edge.
    worst = 0.0
    for x, y, w, h in regions:
        width_mm = width_px / px_per_mm
        height_mm = height_px / px_per_mm
        for side, into in (("left", depths["left"] - x),
                           ("top", depths["top"] - y),
                           ("right", (x + w) - (width_mm - depths["right"])),
                           ("bottom", (y + h) - (height_mm - depths["bottom"]))):
            if depths[side] > 0:
                worst = max(worst, min(into, depths[side]))
    return regions, round(max(0.0, worst), 2)


def _regions_mm(ring_detail, px_per_mm):
    """[x, y, w, h] in page mm of the 10 mm tiles holding enough of `ring_detail`, merged into blocks."""
    import numpy

    height_px, width_px = ring_detail.shape
    tile_px = max(2, int(round(REGION_TILE_MM * px_per_mm)))
    tiles_high = (height_px + tile_px - 1) // tile_px
    tiles_wide = (width_px + tile_px - 1) // tile_px
    marked = numpy.zeros((tiles_high, tiles_wide), dtype=bool)
    for row in range(tiles_high):
        for col in range(tiles_wide):
            patch = ring_detail[row * tile_px:(row + 1) * tile_px,
                                col * tile_px:(col + 1) * tile_px]
            if patch.size and float(patch.mean()) >= REGION_TILE_DETAIL_SHARE:
                marked[row, col] = True
    if not marked.any():
        return []
    regions_px = _union_touching(_merge_tiles(marked, tile_px, width_px, height_px), tile_px)
    return [[round(x / px_per_mm, 1), round(y / px_per_mm, 1),
             round(w / px_per_mm, 1), round(h / px_per_mm, 1)]
            for x, y, w, h in regions_px]


def _shaped_intrusion_regions(detail, px_per_mm, template_lines, expected):
    """`_intrusion_regions` for a template's own shapes: the keep-out ring is inside its bleed outline and
    outside its safe outline, not a rectangle inset from the page. A flag's curve crossed the rectangular
    ring, and the edge of the flag itself read as content 33 mm into it (2026-10-31).

    The artwork's own outer edge is left out — a band a bleed and `SILHOUETTE_BAND_MM` deep inside the
    bleed outline, where the contrast is the product's edge against the paper, not a logo. The depth is
    how far the deepest detail sits outside the safe outline, grown a pixel at a time.
    """
    import numpy

    height_px, width_px = detail.shape
    scale = expected.get("scale", 1) or 1
    band_px = int(round((expected["bleed_mm"] / scale + SILHOUETTE_BAND_MM) * px_per_mm))
    ring = _shrunk(_filled(template_lines["bleed"], px_per_mm, width_px, height_px), band_px)
    safe = _filled(template_lines["safe"], px_per_mm, width_px, height_px)
    ring_detail = detail & ring & ~safe
    regions = _regions_mm(ring_detail, px_per_mm)
    if not regions:
        return [], 0.0
    reached, steps = safe, 0
    limit = int(numpy.ceil((expected["bleed_mm"] + expected["safe_mm"]) / scale * px_per_mm))
    while steps < limit and (ring_detail & ~reached).any():
        reached, steps = _grown(reached, 1), steps + 1
    return regions, round(steps / px_per_mm, 2)


def _filled(polylines, px_per_mm, width_px, height_px):
    from PIL import Image, ImageDraw
    import numpy

    canvas = Image.new("1", (width_px, height_px), 0)
    draw = ImageDraw.Draw(canvas)
    for polyline in polylines:
        draw.polygon([(x * px_per_mm, y * px_per_mm) for x, y in polyline], fill=1)
    return numpy.asarray(canvas, dtype=bool)


def _grown(mask, steps):
    """The mask grown by `steps` pixels, four-connected, never wrapping round the page edge."""
    grown = mask.copy()
    for _ in range(steps):
        before = grown.copy()
        grown[1:, :] |= before[:-1, :]
        grown[:-1, :] |= before[1:, :]
        grown[:, 1:] |= before[:, :-1]
        grown[:, :-1] |= before[:, 1:]
    return grown


def _shrunk(mask, steps):
    return ~_grown(~mask, steps)


def _union_touching(rectangles, gap_px):
    """Rectangles closer than one tile fuse into their bounding box, to a fixpoint.

    Row-run stacking alone left confetti: a checkerboard's runs alternate 50-wide and 40-wide, so
    nothing stacked and one solid block came out as eight strips — exactly the failure the plan
    predicted. Painted markers want the honest block. O(n²) per pass, n is single digits here.
    """
    rectangles = list(rectangles)
    fused = True
    while fused:
        fused = False
        for i in range(len(rectangles)):
            for j in range(i + 1, len(rectangles)):
                ax, ay, aw, ah = rectangles[i]
                bx, by, bw, bh = rectangles[j]
                if not (ax - gap_px < bx + bw and bx - gap_px < ax + aw
                        and ay - gap_px < by + bh and by - gap_px < ay + ah):
                    continue
                x = min(ax, bx)
                y = min(ay, by)
                width = max(ax + aw, bx + bw) - x
                height = max(ay + ah, by + bh) - y
                # Fuse only when the pieces genuinely FILL their union. A ring of border tiles
                # passes the touching test all the way around and its bbox is the whole page —
                # drawn on the model, that was one giant frame around everything, which reads as
                # "your entire file is wrong". Hollow unions stay separate strips instead.
                if (aw * ah + bw * bh) < 0.55 * width * height:
                    continue
                rectangles[i] = (x, y, width, height)
                rectangles.pop(j)
                fused = True
                break
            if fused:
                break
    return rectangles


def _merge_tiles(marked, tile_px, width_px, height_px):
    """Marked tiles → few axis-aligned pixel rectangles: row-runs, then equal runs stack."""
    runs_by_row = []
    for row_index, row in enumerate(marked):
        runs, start = [], None
        for col_index, flag in enumerate(list(row) + [False]):
            if flag and start is None:
                start = col_index
            elif not flag and start is not None:
                runs.append((start, col_index))
                start = None
        runs_by_row.append(runs)

    rectangles = []
    open_rects = {}                                   # (col_start, col_end) -> [row_start, row_end)
    for row_index in range(len(runs_by_row) + 1):
        runs = set(runs_by_row[row_index]) if row_index < len(runs_by_row) else set()
        for span, (row_start, _row_end) in list(open_rects.items()):
            if span in runs:
                open_rects[span] = [row_start, row_index + 1]
                runs.discard(span)
            else:
                rectangles.append((span, tuple(open_rects.pop(span))))
        for span in runs:
            open_rects[span] = [row_index, row_index + 1]

    out = []
    for (col_start, col_end), (row_start, row_end) in rectangles:
        x = col_start * tile_px
        y = row_start * tile_px
        out.append((x, y,
                    min(col_end * tile_px, width_px) - x,
                    min(row_end * tile_px, height_px) - y))
    return out


def _bytes(data):
    return bytes(data) if isinstance(data, (bytes, bytearray)) else data.read()
