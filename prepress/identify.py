"""Read a returned file's stamp — which template was this designed on?

This is the half that makes the loop honest. The in-house tool this comes from GUESSES the template
from page size, filename and inner strokes, and that guess has been wrong in production: it once
picked the wrong one of three nested outlines and produced a cut 12 mm off, and a whole word-overlap
matcher exists because filename matching kept missing. Here the template was ISSUED by us, so the
answer is looked up rather than inferred.

Designers do flatten and re-export, and some of them will lose the stamp. That is expected, not a
defect — `identify` says so plainly and the caller falls back to measuring geometry, rather than
pretending it knows.
"""
import json
from itertools import islice

from . import PDFIUM_LOCK
from .generate import STAMP_KEY, STAMP_VERSION


class Identification(dict):
    """A stamp reading. Truthy when a template was recognised."""

    def __bool__(self):
        return bool(self.get("recognised"))


def _unrecognised(reason):
    return Identification(recognised=False, reason=reason, page=None, stamp=None)


def read_stamp(pdf_bytes, page_index=0):
    """The stamp on one page of a returned file, or an unrecognised result explaining why."""
    import pikepdf

    try:
        with pikepdf.open(_stream(pdf_bytes)) as pdf:
            if page_index >= len(pdf.pages):
                return _unrecognised(f"The file has {len(pdf.pages)} page(s); page "
                                     f"{page_index + 1} was asked for.")
            raw = pdf.pages[page_index].obj.get(pikepdf.Name(STAMP_KEY))
            if raw is None:
                return _unrecognised("No template stamp — this file was not made from one of our "
                                     "templates, or it was flattened on export.")
            stamp = json.loads(str(raw))
    except json.JSONDecodeError:
        return _unrecognised("The template stamp is damaged and cannot be read.")
    except Exception as error:                      # noqa: BLE001 — a bad upload is an ANSWER here
        return _unrecognised(f"The file could not be opened as a PDF ({type(error).__name__}).")

    if stamp.get("v") != STAMP_VERSION:
        return _unrecognised(f"The stamp is version {stamp.get('v')}, this build reads "
                             f"version {STAMP_VERSION}.")
    return Identification(recognised=True, reason="", page=page_index, stamp=stamp)


def stamped_geometry(stamp):
    """Rebuild the boxes the template was drawn with, in full-size millimetres.

    Deliberately recomputed from the stamped netto/bleed/safe rather than stored as three rectangles:
    one source of truth means a returned file cannot claim geometry that contradicts its own numbers.
    """
    width, height = (float(v) for v in stamp["netto_mm"])
    bleed, safe = float(stamp["bleed_mm"]), float(stamp["safe_mm"])
    # A template built from a SHAPED production file states its page outright, because that page is
    # not netto plus bleed on each side — a flag's sheet is bigger than its cut in ways no arithmetic
    # recovers. A checker that assumed otherwise would fail every correct return of such a template.
    # The declared page is the sheet AS DRAWN; a sheet template drawn at 1:N (from_template `scale`)
    # states full-size geometry everywhere else in the stamp, so its page is scaled up to match.
    scale = int(stamp.get("scale", 1) or 1)
    declared_page = stamp.get("page_mm")
    brutto = ((float(declared_page[0]) * scale, float(declared_page[1]) * scale) if declared_page
              else (width + 2 * bleed, height + 2 * bleed))
    return {
        "netto_mm": (width, height),
        "brutto_mm": brutto,
        "safe_mm_box": (width - 2 * safe, height - 2 * safe),
        "bleed_mm": bleed,
        "safe_mm": safe,
        # What finishing eats per side, and the resulting total inset. Present only when the shop
        # set them; measure._ring_depths_mm checks each side against its own total. A BACK page
        # is printed mirrored, so its tunnel sits on the other side of the file.
        "sewn_sides_mm": _mirror_sides(stamp.get("sewn_sides_mm"), stamp.get("mirrored")),
        "safe_sides_mm": _mirror_sides(stamp.get("safe_total_sides_mm"), stamp.get("mirrored")),
        # The order's choice, in the FRONT frame: what the customer asked for, for the settings card.
        "finishing": stamp.get("finishing"),
        "scale": scale,
        # Page furniture, not artwork. The template page is brutto/scale PLUS this, so the checker
        # has to know about it — otherwise a perfectly correct return fails its own size rule.
        "strip_mm": float(stamp.get("strip_mm", 0.0) or 0.0),
        "material_id": stamp.get("material"),
        "label": stamp.get("label", ""),
        # Present only on templates generated from an imported production file.
        "template": stamp.get("template"),
    }


def _mirror_sides(sides, mirrored):
    """Per-side values as they fall on a mirrored page: left and right trade places."""
    if not sides or not mirrored:
        return sides
    return {**sides, "left": sides.get("right"), "right": sides.get("left")}


def printed_token(pdf_bytes, page_index=0):
    """The drawn identity (`prepress-open:<token>` in the bleed corner), for files REBUILT by a
    design app: an Illustrator/Affinity/Corel export discards the page-dictionary stamp, but the
    template's drawn text survives as long as its layer was kept. Returns the token or None —
    never raises, because an unreadable file simply has no printed identity."""
    import io
    import re

    import pypdfium2

    try:
        with PDFIUM_LOCK:
            document = pypdfium2.PdfDocument(io.BytesIO(pdf_bytes))
            try:
                if page_index >= len(document):
                    return None
                text = document[page_index].get_textpage().get_text_bounded()
            finally:
                document.close()
    except Exception:                               # noqa: BLE001 — no text layer = no token
        return None
    match = re.search(r"prepress-open:([A-Za-z0-9_-]{4,32})", text or "")
    return match.group(1) if match else None


def page_size_mm(pdf_bytes, page_index=0):
    """The actual page size of a returned file, for comparing against what the stamp expects."""
    import pikepdf

    with pikepdf.open(_stream(pdf_bytes)) as pdf:
        box = [float(v) for v in pdf.pages[page_index].mediabox]
        return ((box[2] - box[0]) * 25.4 / 72, (box[3] - box[1]) * 25.4 / 72)


def declared_boxes_mm(pdf_bytes, page_index=0):
    """Every page box the file DECLARES, as (width, height) in millimetres: media, crop, bleed, trim,
    art.

    Worth reading rather than inferring. A designer who set their document up properly declares a
    TrimBox, and that is a stronger statement of intent than the page size alone — page size says
    "this is how big the sheet is", TrimBox says "this is where I expect you to cut". Files that
    declare one and disagree with the template are a different problem from files that were simply
    resized, and the two deserve different messages.

    Only present boxes are returned; roughly one real file in six declares any (measured on the
    in-house corpus), so absence is normal and must not read as an error.
    """
    return box_sizes_mm(declared_box_rects_mm(pdf_bytes, page_index))


def declared_box_rects_mm(pdf_bytes, page_index=0):
    """The same boxes WHERE they sit, as (left, bottom, right, top) in millimetres: whether one box
    lies inside another is a question about positions, which the sizes cannot answer."""
    import pikepdf

    rects = {}
    with pikepdf.open(_stream(pdf_bytes)) as pdf:
        page = pdf.pages[page_index]
        for attribute in ("mediabox", "cropbox", "bleedbox", "trimbox", "artbox"):
            raw = page.obj.get(pikepdf.Name("/" + attribute[:-3].title() + "Box"))
            if raw is None:
                continue
            try:
                x0, y0, x1, y1 = (float(v) * 25.4 / 72 for v in raw)
            except (TypeError, ValueError):
                continue
            rects[attribute] = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
    return rects


def box_sizes_mm(rects):
    return {name: (right - left, top - bottom) for name, (left, bottom, right, top) in rects.items()}


# Annotations that are links or their pop-up windows are everywhere (Word and InDesign exports carry
# many) and print as nothing, so they say nothing.
QUIET_ANNOTATIONS = ("/Link", "/Popup")
# Annotations read per page: a hostile file cannot make the list endless.
MAX_ANNOTATIONS_READ = 500
# How far up the page tree `/Rotate` is looked for (it is inheritable).
MAX_PAGE_TREE_DEPTH = 16


def judged_page_facts(pdf_bytes, page_index=0):
    """What the JUDGED page carries that a RIP may treat differently from a viewer: its rotation flag
    and any comment, stamp or form field. Read per page, like the boxes — page 1 used to answer for
    every page. Read off the file AS SENT: `upright`'s copy no longer carries the flag."""
    import pikepdf

    with pikepdf.open(_stream(pdf_bytes)) as pdf:
        page = pdf.pages[page_index].obj
        return {"page_rotate": _page_rotation(page), "annotations_found": _has_markup(pdf, page)}


def _page_rotation(page):
    """The page's `/Rotate` in degrees, own or inherited, 0 when it has none."""
    node = page
    for _level in range(MAX_PAGE_TREE_DEPTH):
        if node is None:
            break
        rotate = node.get("/Rotate")
        if rotate is not None:
            try:
                return int(rotate) % 360
            except (TypeError, ValueError):
                return 0
        node = node.get("/Parent")
    return 0


def upright(pdf_bytes, page_index=0):
    """The file with the judged page's `/Rotate` applied to its content, boxes and annotations and
    the flag cleared (QPDF's flattenRotation): the page in the frame pdfium renders and a viewer
    shows. Every number read off the boxes or the content stream then agrees with the render — a
    `/Rotate 90` page was sized in one frame and inked in the other (plan section 2.4).

    Falls back to the bytes as sent when the file will not flatten: that is the old frame, and
    `check_orientation` still says the flag is there."""
    import io

    import pikepdf

    try:
        with pikepdf.open(_stream(pdf_bytes)) as pdf:
            pdf.pages[page_index].flatten_rotation()
            flattened = io.BytesIO()
            pdf.save(flattened)
            return flattened.getvalue()
    except Exception:                               # noqa: BLE001 — unflattened is still a verdict
        return pdf_bytes


def _has_markup(pdf, page):
    """A comment, stamp or form field on the page, or any field in the document's form."""
    try:
        for annotation in islice(page.get("/Annots", []), MAX_ANNOTATIONS_READ):
            if str(annotation.get("/Subtype")) not in QUIET_ANNOTATIONS:
                return True
        form = pdf.Root.get("/AcroForm")
        fields = form.get("/Fields") if form is not None else None
        return fields is not None and len(fields) > 0
    except Exception:                               # noqa: BLE001 — an odd annotation is not a verdict
        return False


def _stream(pdf_bytes):
    import io

    return io.BytesIO(pdf_bytes) if isinstance(pdf_bytes, (bytes, bytearray)) else pdf_bytes
