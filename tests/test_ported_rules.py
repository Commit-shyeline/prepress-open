"""The rules ported from the in-house engine, and the two things a shop owns about them.

Every PDF here is authored on the spot with reportlab rather than mocked, because the questions being
asked — is this a Separation, is that colour space RGB, does a font survive an export — are questions
about real PDF objects, and a mocked fact dict would pass whatever the extractor happened to produce.
The extractors themselves were checked against the PyMuPDF engine they replace on real production
files; that comparison is recorded in `prepress/structure.py`.

Run: python -m pytest tests -q
"""
import io
import os
import sys

import pytest
from reportlab.lib.colors import CMYKColorSep
from reportlab.pdfgen import canvas

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from prepress import generate, identify, item, materials, messages, rules, structure  # noqa: E402

BANNER = {"id": "banner-frontlit-510", "name": "Banner frontlit 510 g", "bleed_mm": 20,
          "safe_mm": 30, "min_dpi": 100, "max_width_mm": 1600, "colour": "cmyk", "notes": "",
          "spec_position": "panel", "cut_path": False}
STICKER = dict(BANNER, id="naklejka-cieta", name="Naklejka cięta", cut_path=True)
ANY_COLOUR = dict(BANNER, id="dowolne-kolory", colour="any")


def _pdf(draw, pages=1):
    """A minimal real PDF. `draw(canvas)` is called once per page."""
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(200, 200))
    for _ in range(pages):
        draw(pdf)
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def _facts(pdf_bytes, filename="plik.pdf"):
    """Structural facts only — the geometry rules are covered in test_round_trip."""
    declared = structure.facts(pdf_bytes, filename)
    return {key: value for key, value in declared.items() if key not in ("readable", "reason")}


def _expected():
    return identify.stamped_geometry(generate.stamp_payload(item.resolve(BANNER, 1000, 2000)))


def _one(findings, rule_id):
    hits = [f for f in findings if f["id"] == rule_id]
    return hits[0] if hits else None


# ── The extractor, on files that really contain what is being looked for ─────

def test_a_separation_is_read_back_by_name():
    """The colorant NAME is the only reliable signal for a die line, so it has to survive the read."""
    def draw(pdf):
        pdf.setStrokeColor(CMYKColorSep(0, 1, 1, 0, spotName="Cut"))
        pdf.rect(10, 10, 100, 100, stroke=1, fill=0)
        pdf.setFillColor(CMYKColorSep(0, 0, 0, 1, spotName="PANTONE 711 C"))
        pdf.rect(20, 20, 50, 50, stroke=0, fill=1)

    facts = _facts(_pdf(draw))
    assert facts["spot_names"] == ["Cut", "PANTONE 711 C"]
    # The whole point of the split: one is an instruction to a machine, the other is an ink.
    assert structure.cut_spots(facts["spot_names"]) == ["Cut"]
    assert structure.ink_spots(facts["spot_names"]) == ["PANTONE 711 C"]


def test_a_pdf_name_escape_is_decoded():
    """`#20` is a space in a PDF name. Left encoded it is unreadable in a report and unmatchable."""
    def draw(pdf):
        pdf.setFillColor(CMYKColorSep(0, 0, 0, 1, spotName="LINIA SZYCIA"))
        pdf.rect(5, 5, 20, 20, stroke=0, fill=1)

    facts = _facts(_pdf(draw))
    assert facts["spot_names"] == ["LINIA SZYCIA"]
    # A Polish finishing separation is technical, not an ink to convert — a stem match, not a word.
    assert structure.ink_spots(facts["spot_names"]) == []


def test_an_unreadable_file_is_an_answer_not_a_crash():
    facts = structure.facts(b"this is not a pdf", "nope.pdf")
    assert facts["readable"] is False and facts["reason"]
    assert facts["fonts"] == [] and facts["pages"] == 0


def test_the_filename_rules_read_the_name_only():
    assert structure.filename_facts("baner-800x2000mm.pdf") == {
        "extension": "pdf", "has_diacritics": False, "extra_dots": False, "has_spaces": False,
        "named_size_mm": [800.0, 2000.0], "named_unit_stated": True}
    assert structure.filename_facts("ulotka.wersja2.pdf")["extra_dots"] is True
    assert structure.filename_facts("łąka.pdf")["has_diacritics"] is True


def test_letters_without_a_decomposition_count_as_diacritics():
    """`ł` has no combining form, so only the non-ASCII-letter half sees it."""
    for name in ("biały.pdf", "Łódź.pdf", "ą.pdf"):      # the last one is already decomposed
        assert structure.filename_facts(name)["has_diacritics"] is True, name
    for name in ("800×2000.pdf", "baner_800x2000.pdf"):         # × is not a letter
        assert structure.filename_facts(name)["has_diacritics"] is False, name


def _separation_facts(*names):
    def draw(pdf):
        for index, name in enumerate(names):
            pdf.setFillColor(CMYKColorSep(0, 0, 0, 1, spotName=name))
            pdf.rect(10 + index * 30, 20, 20, 20, stroke=0, fill=1)
    return _facts(_pdf(draw))


def test_white_ink_is_a_special_ink_and_never_a_pantone_to_convert():
    facts = _separation_facts("White")
    assert structure.ink_spots(["White"]) == []
    assert rules.check_spot_inks(facts) is None
    finding = rules.check_special_inks(facts)
    assert finding["code"] == "check.special_inks.found" and finding["level"] == "info"
    assert finding["values"] == {"inks": "White"}
    ids = {f["id"] for f in rules.run(facts, _expected(), BANNER)}
    assert "special_inks" in ids and "spot_inks" not in ids


def test_a_pantone_is_still_converted_and_black_and_cut_white_are_neither():
    pantone = _separation_facts("PANTONE 711 C")
    assert rules.check_spot_inks(pantone)["code"] == "check.spot_inks.found"
    assert rules.check_special_inks(pantone) is None
    for name in ("Black", "Cut White"):                         # "lack" must not match; technical wins
        facts = _separation_facts(name)
        assert rules.check_spot_inks(facts) is None, name
        assert rules.check_special_inks(facts) is None, name


def test_special_inks_say_not_applicable_for_a_raster():
    from prepress import raster
    assert raster.facts(b"not an image", "a.png")["special_inks"] is None
    assert rules.check_special_inks({"special_inks": None}) is None


# ── Tier A of docs/plan-check-elements.md: seven checks on data we already read ──

def _image_bytes(mode, image_format, size=(40, 20)):
    from PIL import Image
    holder = io.BytesIO()
    Image.new(mode, size).save(holder, format=image_format)
    return holder.getvalue()


def _raster_facts(mode, image_format, filename="a.png"):
    from prepress import raster
    return raster.facts(_image_bytes(mode, image_format), filename)


def _with_page_edit(pdf_bytes, edit):
    import pikepdf
    with pikepdf.open(io.BytesIO(pdf_bytes)) as pdf:
        edit(pdf, pdf.pages[0].obj)
        saved = io.BytesIO()
        pdf.save(saved)
    return saved.getvalue()


def _boxed_facts(pdf_bytes, filename="plik.pdf"):
    return dict(_facts(pdf_bytes, filename), declared_boxes_mm=identify.declared_boxes_mm(pdf_bytes))


def _crop_inside_media(pdf, page):
    import pikepdf
    page[pikepdf.Name.CropBox] = pikepdf.Array([20, 20, 180, 180])


def _crop_equal_to_media(pdf, page):
    import pikepdf
    page[pikepdf.Name.CropBox] = page.MediaBox


def test_a_crop_box_smaller_than_the_media_box_is_said_at_full_size():
    facts = _boxed_facts(_with_page_edit(_pdf(lambda pdf: None), _crop_inside_media))
    finding = rules.check_page_boxes(facts, _expected())
    assert finding["code"] == "check.page_boxes.crop_differs" and finding["level"] == "info"
    assert finding["values"] == {"crop_w": "56", "crop_h": "56", "media_w": "71", "media_h": "71"}


def test_a_crop_box_equal_to_the_media_box_or_absent_says_nothing():
    assert rules.check_page_boxes(_boxed_facts(_pdf(lambda pdf: None)), _expected()) is None
    equal = _boxed_facts(_with_page_edit(_pdf(lambda pdf: None), _crop_equal_to_media))
    assert "cropbox" in equal["declared_boxes_mm"]
    assert rules.check_page_boxes(equal, _expected()) is None
    assert rules.check_page_boxes({"declared_boxes_mm": {}}, _expected()) is None


def test_a_grey_only_file_is_told_it_prints_black_only():
    for facts in (_raster_facts("L", "TIFF", "a.tif"), {"colour_spaces": ["ICCBased(Gray)"]}):
        finding = rules.check_colour_mode(facts, material=BANNER)
        assert finding["code"] == "check.colour_mode.gray" and finding["level"] == "info"


def test_a_pdf_with_only_a_grey_image_reads_as_grey():
    from PIL import Image
    from reportlab.lib.utils import ImageReader

    def draw(pdf):
        pdf.drawImage(ImageReader(Image.new("L", (20, 20), 90)), 10, 10, width=50, height=50)

    facts = _facts(_pdf(draw))
    assert facts["colour_spaces"] == ["DeviceGray"]
    assert rules.check_colour_mode(facts, material=BANNER)["code"] == "check.colour_mode.gray"


def test_grey_beside_colour_or_on_a_material_that_does_not_ask_for_cmyk_is_silent():
    mixed = {"colour_spaces": ["DeviceGray", "DeviceCMYK"]}
    assert rules.check_colour_mode(mixed, material=BANNER)["code"] == "check.colour_mode.ok"
    assert rules.check_colour_mode({"colour_spaces": ["DeviceGray", "DeviceRGB"]},
                                   material=BANNER)["code"] == "check.colour_mode.rgb"
    assert rules.check_colour_mode(_raster_facts("L", "TIFF"), material=ANY_COLOUR) is None
    assert rules.check_colour_mode(_raster_facts("CMYK", "TIFF"), material=BANNER)["level"] == "green"


def test_an_indexed_colour_png_is_told_its_palette_is_limited():
    finding = rules.check_palette(_raster_facts("P", "PNG"))
    assert finding["code"] == "check.palette.found" and finding["level"] == "info"


def test_palette_stays_silent_for_full_colour_greyscale_line_art_and_every_pdf():
    for mode in ("RGB", "CMYK", "L", "1"):
        assert rules.check_palette(_raster_facts(mode, "TIFF")) is None, mode
    assert rules.check_palette(_facts(_pdf(lambda pdf: None))) is None


def test_a_name_with_spaces_is_told_so_only_when_nothing_worse_is_wrong_with_it():
    assert structure.filename_facts("baner 800x2000.pdf")["has_spaces"] is True
    finding = rules.check_filename(structure.filename_facts("baner 800x2000.pdf"))
    assert finding["code"] == "check.filename.spaces" and finding["level"] == "info"
    both = structure.filename_facts("baner łódź.pdf")
    assert rules.check_filename(both)["code"] == "check.filename.diacritics"
    for name in ("baner_800x2000.pdf", ""):
        assert rules.check_filename(structure.filename_facts(name)) is None, name


def test_an_extension_that_disagrees_with_the_bytes_is_amber():
    cases = [(_raster_facts("RGB", "PNG", "photo.jpg"), "jpg", "PNG"),
             (_raster_facts("RGB", "JPEG", "photo.png"), "png", "JPEG"),
             (_facts(_pdf(lambda pdf: None), "logo.png"), "png", "PDF")]
    for facts, extension, content in cases:
        finding = rules.check_extension(facts)
        assert finding["code"] == "check.extension.mismatch" and finding["level"] == "amber"
        assert finding["values"] == {"extension": extension, "format": content}


def test_an_extension_that_fits_the_bytes_is_silent():
    honest = [_raster_facts("RGB", "JPEG", name) for name in ("a.jpg", "a.JPG", "a.jpeg")]
    honest += [_raster_facts("RGB", "TIFF", name) for name in ("a.tif", "a.tiff")]
    honest += [_raster_facts("RGB", "PNG", "a.png"), _raster_facts("RGB", "PNG", "no_extension")]
    honest += [_facts(_pdf(lambda pdf: None), name) for name in ("a.pdf", "a.ai", "a")]
    for facts in honest:
        assert rules.check_extension(facts) is None, facts["extension"]
    assert "psd" in structure.extensions_for("PSD")


def test_a_phone_photo_that_pillow_calls_mpo_may_keep_its_jpg_extension():
    from PIL import Image

    from prepress import raster
    holder = io.BytesIO()
    Image.new("RGB", (40, 20)).save(holder, format="MPO", save_all=True,
                                    append_images=[Image.new("RGB", (40, 20), "white")])
    facts = raster.facts(holder.getvalue(), "IMG_0001.jpg")
    assert facts["content_format"] == "MPO"
    assert rules.check_extension(facts) is None


def _pdf_with_separation(colorant):
    import pikepdf

    def edit(pdf, page):
        tint = pdf.make_indirect(pikepdf.Dictionary(FunctionType=2, Domain=[0, 1], N=1,
                                                    C0=[0, 0, 0, 0], C1=[1, 1, 1, 1]))
        space = pikepdf.Array([pikepdf.Name.Separation, pikepdf.Name("/" + colorant),
                               pikepdf.Name.DeviceCMYK, tint])
        page[pikepdf.Name.Resources] = pikepdf.Dictionary(
            ColorSpace=pikepdf.Dictionary(CS0=space))
    return _with_page_edit(_pdf(lambda pdf: None), edit)


def test_the_registration_separation_is_found_and_is_not_a_spot_ink():
    facts = _facts(_pdf_with_separation("All"))
    finding = rules.check_registration_colour(facts)
    assert finding["code"] == "check.registration_colour.found" and finding["level"] == "info"
    assert facts["spot_names"] == []


def test_registration_stays_silent_without_it_for_a_named_spot_and_for_a_raster():
    assert rules.check_registration_colour(_facts(_pdf_with_separation("Cut"))) is None
    assert rules.check_registration_colour(_facts(_pdf(lambda pdf: None))) is None
    raster_facts = _raster_facts("RGB", "PNG")
    assert raster_facts["uses_registration"] is None
    assert rules.check_registration_colour(raster_facts) is None


def test_our_own_output_fires_none_of_the_new_checks():
    """The sheet the app generates, and a sheet built from a template, read back as a customer's
    return: neither may trip a Tier A rule, or the tool scolds its own work."""
    from prepress import from_template, shape
    square = {"start": (50.0, 50.0), "closed": True,
              "segments": [("l", (450.0, 50.0)), ("l", (450.0, 450.0)),
                           ("l", (50.0, 450.0)), ("l", (50.0, 50.0))]}
    template = {"token": "t1", "name": "Szablon testowy", "page_mm": [500.0, 500.0],
                "outlines": [dict(shape.serialise(square), type="cut", safe_base=True)],
                "bleed_mm": 0.0, "safe_mm": 40.0}
    sheets = (("szablon.pdf", generate.build_pdf([item.resolve(BANNER, 1000, 2000)])),
              ("arkusz.pdf", from_template.build_pdf(template)))
    new_checks = {"page_boxes", "palette", "registration_colour", "extension", "layers", "encryption",
                  "orientation", "annotations", "transparency", "pdf_version", "output_intent",
                  "bit_depth"}
    for filename, pdf_bytes in sheets:
        findings = rules.run(_boxed_facts(pdf_bytes, filename), _expected(), BANNER)
        assert {f["id"] for f in findings} & new_checks == set(), filename
        assert "check.colour_mode.gray" not in {f["code"] for f in findings}, filename
        assert not {"check.fonts.not_embedded", "check.page_boxes.not_nested"} & {
            f["code"] for f in findings}, filename
        assert "check.filename.spaces" not in {f["code"] for f in findings}, filename


# ── Tier B of docs/plan-check-elements.md: ten checks on the file's own structure ──

def _text_pdf():
    return _pdf(lambda pdf: pdf.drawString(20, 100, "x"))


def _unembed_font(pdf, page):
    import pikepdf
    for font in page.Resources.Font.values():
        font.BaseFont, font.Subtype = pikepdf.Name.Arial, pikepdf.Name.TrueType


def _with_layer(on_by_default=True, print_state=None):
    import pikepdf

    def edit(pdf, page):
        layer = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.OCG, Name="Spód"))
        if print_state:
            layer.Usage = pikepdf.Dictionary(
                Print=pikepdf.Dictionary(PrintState=pikepdf.Name("/" + print_state)))
        config = pikepdf.Dictionary(OFF=pikepdf.Array([] if on_by_default else [layer]))
        pdf.Root.OCProperties = pikepdf.Dictionary(OCGs=pikepdf.Array([layer]), D=config)
    return _with_page_edit(_pdf(lambda pdf: None), edit)


def _encrypted(print_highres):
    import pikepdf
    with pikepdf.open(io.BytesIO(_pdf(lambda pdf: None))) as pdf:
        saved = io.BytesIO()
        pdf.save(saved, encryption=pikepdf.Encryption(
            owner="owner", user="", allow=pikepdf.Permissions(print_highres=print_highres)))
    return saved.getvalue()


def _with_rotate(degrees):
    import pikepdf
    return _with_page_edit(_pdf(lambda pdf: None),
                           lambda pdf, page: setattr(page, "Rotate", pikepdf.Integer(degrees)))


def _with_annotation(subtype):
    import pikepdf
    return _with_page_edit(_pdf(lambda pdf: None), lambda pdf, page: setattr(
        page, "Annots", pikepdf.Array([pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.Annot, Subtype=pikepdf.Name("/" + subtype), Rect=[0, 0, 10, 10]))])))


def _with_boxes(**boxes):
    import pikepdf

    def edit(pdf, page):
        for name, rect in boxes.items():
            page[pikepdf.Name("/" + name)] = pikepdf.Array(rect)
    return _with_page_edit(_pdf(lambda pdf: None), edit)


def _saved_as(pdf_bytes, **options):
    import pikepdf
    with pikepdf.open(io.BytesIO(pdf_bytes)) as pdf:
        saved = io.BytesIO()
        pdf.save(saved, **options)
    return saved.getvalue()


def _with_output_intent(condition):
    import pikepdf
    return _with_page_edit(_pdf(lambda pdf: None), lambda pdf, page: setattr(
        pdf.Root, "OutputIntents", pikepdf.Array([pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.OutputIntent, S=pikepdf.Name.GTS_PDFX,
            OutputConditionIdentifier=condition))])))


def _with_sixteen_bit_image():
    import pikepdf

    def edit(pdf, page):
        image = pdf.make_stream(bytes(4 * 4 * 2 * 3))
        image.Type, image.Subtype = pikepdf.Name.XObject, pikepdf.Name.Image
        image.Width, image.Height, image.BitsPerComponent = 4, 4, 16
        image.ColorSpace = pikepdf.Name.DeviceRGB
        page.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im0=image))
    return _with_page_edit(_pdf(lambda pdf: None), edit)


def _boxed_tier_b_facts(pdf_bytes):
    rects = identify.declared_box_rects_mm(pdf_bytes, 0)
    return dict(_facts(pdf_bytes), declared_boxes_rect_mm=rects,
                declared_boxes_mm=identify.box_sizes_mm(rects),
                **identify.judged_page_facts(pdf_bytes, 0))


def test_b1_a_font_missing_from_the_file_is_amber_and_a_standard_or_embedded_one_is_not():
    facts = _facts(_with_page_edit(_text_pdf(), _unembed_font))
    finding = rules.check_fonts_converted(facts)
    assert finding["code"] == "check.fonts.not_embedded" and finding["level"] == "amber"
    assert "Arial" in finding["values"]["fonts"]
    assert _facts(_text_pdf())["fonts_not_embedded"] == []          # Helvetica: one of the 14
    assert rules.check_fonts_converted(_facts(_text_pdf()))["code"] == "check.fonts.present"
    assert _raster_facts("RGB", "PNG")["fonts_not_embedded"] is None


def test_b2_a_layer_switched_off_or_not_printing_is_amber_and_a_live_one_is_silent():
    hidden = rules.check_layers(_facts(_with_layer(on_by_default=False)))
    assert hidden["code"] == "check.layers.hidden" and hidden["level"] == "amber"
    assert hidden["values"] == {"layers": "Spód"}
    silent_print = rules.check_layers(_facts(_with_layer(print_state="OFF")))
    assert silent_print["code"] == "check.layers.non_printing" and silent_print["level"] == "amber"
    assert rules.check_layers(_facts(_with_layer())) is None
    assert rules.check_layers(_facts(_pdf(lambda pdf: None))) is None
    assert rules.check_layers(_raster_facts("RGB", "PNG")) is None


def test_b3_a_file_that_forbids_printing_is_amber_and_a_plain_one_is_silent():
    restricted = _facts(_encrypted(print_highres=False))
    assert restricted["encryption"] == "restricted"
    finding = rules.check_encryption(restricted)
    assert finding["code"] == "check.encryption.restricted" and finding["level"] == "amber"
    allowed = rules.check_encryption(_facts(_encrypted(print_highres=True)))
    assert allowed["code"] == "check.encryption.on" and allowed["level"] == "info"
    assert rules.check_encryption(_facts(_pdf(lambda pdf: None))) is None
    assert rules.check_encryption(_raster_facts("RGB", "PNG")) is None


def test_b4_a_rotation_held_as_a_flag_is_reported_and_an_upright_page_is_silent():
    from PIL import Image
    from prepress import raster
    pdf_finding = rules.check_orientation(identify.judged_page_facts(_with_rotate(90), 0))
    assert pdf_finding["code"] == "check.orientation.pdf_rotate" and pdf_finding["level"] == "info"
    assert pdf_finding["values"] == {"degrees": 90}
    exif = Image.Exif()
    exif[0x0112] = 6
    holder = io.BytesIO()
    Image.new("RGB", (40, 20)).save(holder, format="JPEG", exif=exif)
    exif_finding = rules.check_orientation(raster.facts(holder.getvalue(), "a.jpg"))
    assert exif_finding["code"] == "check.orientation.exif" and exif_finding["level"] == "amber"
    for upright in (_with_rotate(0), _with_rotate(360), _pdf(lambda pdf: None)):
        assert rules.check_orientation(identify.judged_page_facts(upright, 0)) is None
    assert rules.check_orientation(_raster_facts("RGB", "JPEG", "a.jpg")) is None


@pytest.mark.parametrize("orientation,fires", [(None, False), (0, False), (1, False), (9, False),
                                               (2, True), (3, True), (4, True), (5, True),
                                               (6, True), (7, True), (8, True)])
def test_b4_only_a_real_exif_turn_or_mirror_is_reported(orientation, fires):
    finding = rules.check_orientation({"exif_orientation": orientation})
    assert (finding is not None) == fires
    if fires:
        assert finding["code"] == "check.orientation.exif" and finding["level"] == "amber"


# The transpose that UNDOES each EXIF orientation: how a camera stores a frame a viewer shows
# upright. 6 and 8 undo each other; every other one is its own inverse.
def _stored_from_shown(orientation):
    from PIL import Image
    return {2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180,
            4: Image.Transpose.FLIP_TOP_BOTTOM, 5: Image.Transpose.TRANSPOSE,
            6: Image.Transpose.ROTATE_90, 7: Image.Transpose.TRANSVERSE,
            8: Image.Transpose.ROTATE_270}.get(orientation)


def _exif_raster(shown, orientation, dpi=(254, 254), image_format="PNG"):
    """`shown` stored as a camera would under `orientation` — checked against Pillow's own reading
    of the tag, so the fixture cannot share a mistake with the code under test. A TIFF carries the
    tag in its own IFD, and Pillow turns a TIFF itself while decoding — a different path."""
    from PIL import Image, ImageOps
    method = _stored_from_shown(orientation)
    stored = shown if method is None else shown.transpose(method)
    kwargs = {"dpi": dpi}
    if orientation is not None and image_format == "TIFF":
        kwargs["tiffinfo"] = {0x0112: orientation}
    elif orientation is not None:
        exif = Image.Exif()
        exif[0x0112] = orientation
        kwargs["exif"] = exif
    holder = io.BytesIO()
    stored.save(holder, format=image_format, **kwargs)
    with Image.open(io.BytesIO(holder.getvalue())) as reread:
        assert ImageOps.exif_transpose(reread).tobytes() == shown.tobytes()
    return holder.getvalue()


@pytest.mark.parametrize("image_format", ["PNG", "TIFF"])
@pytest.mark.parametrize("orientation", [None, 1, 2, 3, 4, 5, 6, 7, 8])
def test_b4_every_exif_orientation_is_measured_as_shown(orientation, image_format):
    """Turned or mirrored, the size, the measured pixels and the preview are the frame a viewer
    shows: 30 × 20 px at 10 px/mm, a red corner top-left."""
    from PIL import Image
    from prepress import raster
    shown = Image.new("RGB", (30, 20), (20, 30, 120))
    shown.paste((230, 20, 20), (0, 0, 5, 5))
    data = _exif_raster(shown, orientation, image_format=image_format)
    assert tuple(round(v, 6) for v in raster.page_mm(data)) == (3.0, 2.0)
    array, px_per_mm, dpi = raster.render_array(data, 0, (3.0, 2.0), 10.0, 4000)
    assert array.shape == (20, 30, 3) and px_per_mm == 10.0 and dpi == 254.0
    assert tuple(array[0, 0]) == (230, 20, 20) and tuple(array[-1, -1]) == (20, 30, 120)
    with Image.open(io.BytesIO(raster.preview_png(data))) as preview:
        assert preview.size == (30, 20) and preview.getpixel((0, 0))[:3] == (230, 20, 20)


@pytest.mark.parametrize("image_format", ["PNG", "TIFF"])
def test_b4_a_quarter_turn_swaps_the_dpi_tag_with_the_axes(image_format):
    """The DPI tag belongs to the STORED axes: 254 across, 127 down, turned, is 127 across."""
    from PIL import Image
    from prepress import raster
    data = _exif_raster(Image.new("RGB", (20, 30)), 6, dpi=(254, 127),     # stored 30 × 20 px
                        image_format=image_format)
    assert tuple(round(v, 6) for v in raster.page_mm(data)) == (4.0, 3.0)


@pytest.mark.parametrize("orientation", [None, 1])
def test_b4_an_upright_raster_is_measured_exactly_as_before(orientation):
    """The pipeline that ran before orientation was read: convert, box-resample, nothing else."""
    import numpy
    from PIL import Image
    from prepress import raster
    shown = Image.radial_gradient("L").convert("RGB").resize((300, 200))
    data = _exif_raster(shown, orientation)
    array, _, _ = raster.render_array(data, 0, (30.0, 20.0), 2.0, 4000)
    assert numpy.array_equal(array, numpy.asarray(shown.resize((60, 40), Image.Resampling.BOX)))


def test_b5_a_comment_is_found_and_a_link_or_an_empty_page_is_not():
    found = rules.check_annotations(identify.judged_page_facts(_with_annotation("FreeText"), 0))
    assert found["code"] == "check.annotations.found" and found["level"] == "info"
    assert rules.check_annotations(identify.judged_page_facts(_with_annotation("Link"), 0)) is None
    assert rules.check_annotations(identify.judged_page_facts(_pdf(lambda pdf: None), 0)) is None


def test_b6_declared_transparency_is_found_and_an_opaque_page_is_silent():
    def translucent(pdf):
        pdf.setFillAlpha(0.5)
        pdf.rect(10, 10, 50, 50, fill=1)

    finding = rules.check_transparency(_facts(_pdf(translucent)))
    assert finding["code"] == "check.transparency.found" and finding["level"] == "info"
    assert rules.check_transparency(_facts(_pdf(lambda pdf: pdf.rect(10, 10, 50, 50, fill=1)))) is None
    assert rules.check_transparency(_raster_facts("RGB", "PNG")) is None


def test_b7_boxes_that_do_not_nest_are_amber_and_rounding_is_not():
    off_the_sheet = _boxed_tier_b_facts(_with_boxes(TrimBox=[-50, 0, 150, 200]))
    finding = rules.check_page_boxes(off_the_sheet, _expected())
    assert finding["code"] == "check.page_boxes.not_nested" and finding["level"] == "amber"
    rounding = _boxed_tier_b_facts(_with_boxes(TrimBox=[0.1, 0.1, 199.9, 199.9],
                                               BleedBox=[-0.4, -0.4, 200.4, 200.4]))
    assert rules.check_page_boxes(rounding, _expected()) is None
    nested = _boxed_tier_b_facts(_with_boxes(BleedBox=[5, 5, 195, 195], TrimBox=[10, 10, 190, 190]))
    assert rules.check_page_boxes(nested, _expected()) is None
    assert rules.check_page_boxes({"declared_boxes_rect_mm": {}}, _expected()) is None


def test_b8_pdf_two_is_told_and_one_seven_is_silent():
    two = rules.check_pdf_version(_facts(_saved_as(_pdf(lambda pdf: None), force_version="2.0")))
    assert two["code"] == "check.pdf_version.v2" and two["values"] == {"version": "2.0"}
    assert two["level"] == "info"
    assert rules.check_pdf_version(_facts(_pdf(lambda pdf: None))) is None
    assert rules.check_pdf_version(_raster_facts("RGB", "PNG")) is None


def test_b9_a_declared_print_condition_is_named_and_no_intent_is_silent():
    finding = rules.check_output_intent(_facts(_with_output_intent("FOGRA39")))
    assert finding["code"] == "check.output_intent.declared" and finding["level"] == "info"
    assert finding["values"] == {"condition": "FOGRA39"}
    assert rules.check_output_intent(_facts(_pdf(lambda pdf: None))) is None
    assert rules.check_output_intent(_raster_facts("RGB", "PNG")) is None


def test_b10_sixteen_bits_per_channel_is_told_for_a_tiff_and_a_pdf_image():
    tiff = _raster_facts("I;16", "TIFF", "a.tif")
    assert tiff["sixteen_bit"] is True
    finding = rules.check_bit_depth(tiff)
    assert finding["code"] == "check.bit_depth.sixteen" and finding["level"] == "info"
    assert rules.check_bit_depth(_facts(_with_sixteen_bit_image())) is not None
    assert rules.check_bit_depth(_raster_facts("RGB", "TIFF", "a.tif")) is None
    assert rules.check_bit_depth(_facts(_pdf(lambda pdf: None))) is None


# ── Where the rasters land, and at what resolution ──────────────────────────

def _textured_image(width=400, height=200):
    """A real raster, textured so it is not mistaken for a flat fill."""
    from PIL import Image
    from reportlab.lib.utils import ImageReader

    raster = Image.new("RGB", (width, height), (200, 30, 30))
    for x in range(0, width, 8):
        for y in range(0, height, 8):
            raster.putpixel((x, y), (20, 20, 200))
    holder = io.BytesIO()
    raster.save(holder, format="PNG")
    holder.seek(0)
    return ImageReader(holder)


def _page_with_three_placements():
    """One page, three placements whose true resolution we chose, so the answer is known.

    400 px across 200 pt is 144 DPI; the same image rotated is still 144; drawn inside a form at half
    scale it is 100 pt wide, so 288.
    """
    image = _textured_image()
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(1000, 1000))
    pdf.drawImage(image, 0, 800, width=200, height=100)

    pdf.saveState()
    pdf.translate(500, 500)
    pdf.rotate(90)
    pdf.drawImage(image, 0, 0, width=200, height=100)
    pdf.restoreState()

    pdf.beginForm("nested")
    pdf.drawImage(image, 0, 0, width=200, height=100)
    pdf.endForm()
    pdf.saveState()
    pdf.translate(100, 100)
    pdf.scale(0.5, 0.5)
    pdf.doForm("nested")
    pdf.restoreState()

    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def test_resolution_comes_from_the_placement_not_from_the_image():
    """A 4000 px image is 400 DPI on a 250 mm page and 40 DPI on a 2.5 m one, so the pixel count
    alone answers nothing — the placement transform does."""
    placements = structure.placed_images(_page_with_three_placements())
    assert [p["dpi"] for p in placements] == [144, 144, 288]
    assert placements[0]["placed_mm"] == (70.6, 35.3)


def test_a_rotated_placement_is_not_measured_by_its_bounding_box():
    """The trap: a bounding box is axis-aligned, so under a 90° rotation its width belongs to the
    image's pixel HEIGHT. Pairing them reported 112 DPI for a banner that was really 75."""
    rotated = structure.placed_images(_page_with_three_placements())[1]
    assert rotated["dpi"] == 144
    assert rotated["placed_mm"] == (70.6, 35.3)


def test_a_placement_inside_a_form_is_scaled_twice():
    nested = structure.placed_images(_page_with_three_placements())[2]
    assert nested["dpi"] == 288, "the form's own matrix has to compose with the page's CTM"


def test_a_decorative_icon_does_not_condemn_the_artwork():
    """A 36×27 px icon at 72 DPI must not decide the verdict for a 200 DPI banner."""
    artwork = {"px": (2000, 1000), "placed_mm": (500, 250), "dpi": 200, "area_fraction": 0.9}
    icon = {"px": (36, 27), "placed_mm": (12, 9), "dpi": 72, "area_fraction": 0.004}
    assert structure.min_significant_dpi([artwork, icon]) == 200
    # With nothing significant at all, the small ones are all there is to go on.
    assert structure.min_significant_dpi([icon]) == 72
    assert structure.min_significant_dpi([]) is None


def test_a_vector_only_page_has_no_resolution_to_report():
    """None means "no raster", and the rule says so rather than inventing a number."""
    vector_only = _pdf(lambda pdf: pdf.rect(10, 10, 100, 100, stroke=1, fill=0))
    assert structure.placed_images(vector_only) == []
    assert structure.min_significant_dpi(structure.placed_images(vector_only)) is None


# ── The ported rules ────────────────────────────────────────────────────────

def test_an_office_export_is_refused_because_magic_bytes_cannot_catch_it():
    """A Word document saved as PDF *is* a valid PDF; the producer is the only tell."""
    facts = {"producer": "Microsoft Word for Microsoft 365", "creator": ""}
    finding = rules.check_office_origin(facts)
    assert finding["level"] == "red" and finding["values"]["application"] == "Word"
    assert rules.check_office_origin({"producer": "Adobe Illustrator 28.0", "creator": ""}) is None
    # No metadata at all is not evidence of anything.
    assert rules.check_office_origin({}) is None


def test_rgb_is_judged_against_the_material_not_a_constant():
    """`ICCBased` alone says nothing — the profile's component count is what makes it RGB."""
    facts = {"colour_spaces": ["ICCBased(RGB)"]}
    assert rules.check_colour_mode(facts, material=BANNER)["level"] == "amber"
    # A material the shop did not declare CMYK is not judged on colour at all.
    assert rules.check_colour_mode(facts, material=ANY_COLOUR) is None
    assert rules.check_colour_mode({"colour_spaces": ["DeviceCMYK"]},
                                   material=BANNER)["level"] == "green"
    # A CMYK ICC profile is worth a look but is not a fault.
    assert rules.check_colour_mode({"colour_spaces": ["ICCBased(CMYK)"]},
                                   material=BANNER)["level"] == "info"


def test_nothing_declared_means_nothing_said_about_colour():
    """A fully vector file that sets colour inline declares no colour space. Inventing a verdict from
    that absence would be a guess, and `structure.py` states the limit rather than hiding it."""
    assert rules.check_colour_mode({"colour_spaces": []}, material=BANNER) is None


def test_a_cut_separation_is_never_reported_as_an_ink_to_convert():
    """The destructive advice this guard exists for: telling a customer to flatten their die line."""
    finding = rules.check_spot_inks({"spot_names": ["Cut", "Regmark"]})
    assert finding is None
    with_ink = rules.check_spot_inks({"spot_names": ["Cut", "PANTONE 711 C"]})
    assert with_ink["level"] == "amber"
    assert "Cut" not in with_ink["values"]["inks"]


def test_process_inks_under_their_own_names_are_not_extra_inks():
    """A DeviceN image separated into /Cyan /Magenta /Yellow /Black produced the advice "convert
    Cyan to CMYK", which means nothing."""
    assert rules.check_spot_inks({"spot_names": ["Cyan", "Magenta", "Yellow", "Black"]}) is None


def test_the_die_line_is_only_required_where_the_shop_says_it_is():
    no_spots = {"spot_names": []}
    assert rules.check_cut_path(no_spots, material=BANNER) is None
    assert rules.check_cut_path(no_spots, material=STICKER)["level"] == "amber"
    present = rules.check_cut_path({"spot_names": ["Cut"]}, material=STICKER)
    assert present["level"] == "green" and present["values"]["cut"] == "Cut"


def test_live_text_not_a_font_resource_is_what_means_not_converted():
    """A `/Font` resource only proves a font is AVAILABLE. reportlab — which draws this project's own
    templates — registers Helvetica whether or not anything is typed, so a customer who pasted
    artwork over our spec panel would otherwise be told to convert text that is not there."""
    assert rules.check_fonts_converted({"fonts": [], "shows_text": False})["level"] == "green"
    assert rules.check_fonts_converted({"fonts": ["Helvetica"],
                                        "shows_text": False})["level"] == "green"
    finding = rules.check_fonts_converted({"fonts": ["AAAAAA+Montserrat-Bold", "Helvetica"],
                                           "shows_text": True})
    assert finding["level"] == "amber"
    # The subset prefix is how the FILE names a font, not how a human does.
    assert finding["values"]["fonts"] == "Montserrat-Bold, Helvetica"
    # Facts that were never read produce no finding, rather than a pass.
    assert rules.check_fonts_converted({}) is None


def test_text_is_found_inside_a_form_xobject_too():
    """Illustrator nests artwork in forms, and text one level down is still text."""
    def draw(pdf):
        pdf.beginForm("label")
        pdf.setFont("Helvetica", 12)
        pdf.drawString(10, 10, "NAPIS")
        pdf.endForm()
        pdf.doForm("label")

    assert _facts(_pdf(draw))["shows_text"] is True
    assert _facts(_pdf(lambda pdf: pdf.rect(5, 5, 20, 20)))["shows_text"] is False


def test_overprint_is_read_off_the_graphics_state():
    """Injected with pikepdf, because no drawing API turns it on — and a file in the wild has it."""
    import pikepdf

    pdf_bytes = _pdf(lambda pdf: pdf.rect(10, 10, 50, 50, stroke=1, fill=0))
    with pikepdf.open(io.BytesIO(pdf_bytes)) as pdf:
        page = pdf.pages[0]
        state = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name("/ExtGState"), OP=True))
        page.obj["/Resources"]["/ExtGState"] = pikepdf.Dictionary(GS0=state)
        out = io.BytesIO()
        pdf.save(out)
    assert _facts(out.getvalue())["overprint"] is True
    assert rules.check_overprint(_facts(out.getvalue()))["level"] == "amber"
    assert rules.check_overprint(_facts(pdf_bytes)) is None


def test_a_second_page_is_a_mistake_except_on_cut_work():
    """Where the die line lives on its own page, a two-page file is correct by design."""
    facts = _facts(_pdf(lambda pdf: pdf.rect(10, 10, 50, 50), pages=3))
    assert facts["pages"] == 3
    assert rules.check_page_count(facts, material=BANNER)["level"] == "amber"
    assert rules.check_page_count(facts, material=STICKER)["level"] == "info"
    assert rules.check_page_count({"pages": 1}, material=BANNER) is None


def test_a_name_with_both_problems_reports_the_one_that_mangles():
    both = {"has_diacritics": True, "extra_dots": True}
    assert rules.check_filename(both)["code"] == "check.filename.diacritics"
    assert rules.check_filename({"extra_dots": True})["code"] == "check.filename.dots"
    assert rules.check_filename({}) is None


# ── The shop owns the severity ──────────────────────────────────────────────

def test_a_shop_can_silence_a_rule_entirely():
    facts = {"page_mm": (1040, 2040), "fonts": ["Helvetica"], "shows_text": True}
    assert _one(rules.run(facts, _expected(), BANNER), "fonts")["level"] == "amber"
    assert _one(rules.run(facts, _expected(), BANNER, levels={"fonts": "off"}), "fonts") is None


def test_a_shop_can_move_a_rule_between_amber_and_red():
    facts = {"page_mm": (1040, 2040), "colour_spaces": ["ICCBased(RGB)"]}
    findings = rules.run(facts, _expected(), BANNER, levels={"colour_mode": "red"})
    assert _one(findings, "colour_mode")["level"] == "red"
    # And the report's one-line summary follows, because it counts levels rather than rule names.
    assert rules.summarise(findings).startswith("BŁĘDY")


def test_a_pass_is_never_re_graded_into_a_failure():
    """A shop asking for "fonts: red" wants a file WITH fonts flagged, not a clean file called
    broken."""
    facts = {"page_mm": (1040, 2040), "fonts": [], "shows_text": False}
    finding = _one(rules.run(facts, _expected(), BANNER, levels={"fonts": "red"}), "fonts")
    assert finding["level"] == "green"


def test_a_severity_for_a_rule_this_build_does_not_have_is_harmless():
    facts = {"page_mm": (1040, 2040)}
    findings = rules.run(facts, _expected(), BANNER, levels={"a_rule_from_the_future": "red"})
    assert [f for f in findings if f["level"] == "red"] == []


def test_the_severities_survive_a_reword_because_both_are_keyed_on_the_rule_id():
    for rule_id in rules.RULE_IDS:
        assert any(code.startswith(f"check.{rule_id}.")
                   for code in messages.DEFAULT_MESSAGES), rule_id


def test_every_rule_label_points_at_a_message_that_exists():
    """A typo here puts `check.fnots.present` on a control in the admin panel."""
    for rule_id, code in rules.RULE_LABELS.items():
        assert code in messages.DEFAULT_MESSAGES, (rule_id, code)
        assert code.startswith(f"check.{rule_id}."), (rule_id, code)


def test_every_rule_sits_under_exactly_one_of_the_four_panel_headings():
    """A new rule that forgets its heading would land in the panel ungrouped."""
    assert set(rules.RULE_GROUPS) == set(rules.RULE_IDS)
    assert set(rules.RULE_GROUPS.values()) == {"size", "colour", "file", "name"}
    assert rules.RULE_GROUPS["special_inks"] == "colour"
    tier_a = ("page_boxes", "palette", "registration_colour", "extension")
    assert [rules.RULE_GROUPS[rule] for rule in tier_a] == ["size", "colour", "colour", "name"]
    tier_b = ("layers", "encryption", "orientation", "annotations", "transparency", "pdf_version",
              "output_intent", "bit_depth")
    assert [rules.RULE_GROUPS[rule] for rule in tier_b] == [
        "file", "file", "file", "file", "colour", "file", "colour", "file"]


def test_a_label_elides_its_numbers_instead_of_showing_the_template():
    """A control labelled `… {dpi} DPI` is a template leaking into the interface."""
    assert messages.render_label("check.resolution.low") == "Rozdzielczość za niska: … DPI"
    assert "{" not in messages.render_label("check.bleed_coverage.short")
    # A shop's own wording is labelled the same way.
    assert messages.render_label("check.fonts.present",
                                 {"check.fonts.present": "Na krzywe, proszę."}) == "Na krzywe, proszę."


def test_no_check_message_is_keyed_on_a_rule_that_does_not_exist():
    """The typo this catches puts `check.fnots.present` in front of a customer, because an unknown
    code renders as itself rather than raising."""
    known = set(rules.RULE_IDS) | {"rule"}          # `check.rule.failed` is the runner's own
    for code in messages.CHECK_MESSAGES:
        if code.startswith("summary."):
            continue
        assert code.split(".")[1] in known, code


def test_every_how_to_fix_line_belongs_to_a_finding_and_reaches_it():
    """A `.fix` text keyed on a code no rule speaks would never show; and the ones that are keyed
    right must arrive on the finding with their numbers filled in."""
    for code in messages.CHECK_FIXES:
        assert code.removesuffix(".fix") in messages.CHECK_MESSAGES, code
    findings = rules.run(_every_rule_facts(), _expected(), STICKER)
    fixes = {f["code"]: f["fix"] for f in findings}
    assert fixes["check.resolution.low"].startswith("Podmień obraz na większy")
    assert not any("{" in fix for fix in fixes.values()), fixes
    assert all("fix" in f for f in findings)


def _every_rule_facts():
    """Synthetic facts that make every rule speak at least once."""
    return {"page_mm": (900, 1800), "fonts": ["X"], "shows_text": True,
             "overprint": True, "pages": 4,
             "has_diacritics": True, "colour_spaces": ["ICCBased(RGB)"],
             "spot_names": ["PANTONE 711 C"], "special_inks": ["White"],
             "producer": "Microsoft Word",
             "blank_edges_mm": (9, 0, 0, 0), "safe_intrusion_mm": 4.0, "min_dpi": 20,
             "guides_present": True,
             "declared_boxes_mm": {"trimbox": (980, 1980), "mediabox": (1000, 2000),
                                   "cropbox": (900, 1900)},
             "text_min_height_mm": 4.0, "named_size_mm": [800, 2000], "named_unit_stated": True,
             "raster_alpha": True, "raster_mode": "P", "uses_registration": True,
             "extension": "pdf", "content_format": "PNG",
             "layers_hidden": ["Spód"], "encryption": "restricted", "page_rotate": 90,
             "annotations_found": True, "transparency": True, "pdf_version": "2.0",
             "output_intent": "FOGRA39", "sixteen_bit": True,
             "die": {"colorant": "Cut", "origin_mm": (10, 10), "size_mm": (50, 50),
                     "page_mm": (70, 70), "length_mm": 200, "contours": 1, "closed": True,
                     "filled": True, "bare_perimeter": 0.5}}


def test_every_rule_the_panel_offers_is_a_rule_that_runs():
    """RULE_IDS is what an admin's saved severities are keyed on, so a stale entry there is a control
    that silently does nothing."""
    assert len(rules.RULE_IDS) == len(rules.RULES)
    facts = _every_rule_facts()
    produced = {f["id"] for f in rules.run(facts, _expected(), STICKER)}
    # The split rule only has something to say about a job too wide for the roll both ways round.
    huge = identify.stamped_geometry(generate.stamp_payload(item.resolve(BANNER, 6000, 7000)))
    produced |= {f["id"] for f in rules.run(facts, huge, STICKER)}
    # With a die on cut work the page-edge bleed and safe-area rules step aside for cut_margins;
    # without one they speak.
    produced |= {f["id"] for f in rules.run({k: v for k, v in facts.items() if k != "die"},
                                            _expected(), STICKER)}
    assert set(rules.RULE_IDS) - produced == set(), set(rules.RULE_IDS) - produced


# What `rules.run` gave on 2026-11-19, before per-material levels: (id, code, level), worst first.
# Pinned so no later step can change a shop's verdicts by accident. "shop" = fonts off, colour red.
GOLDEN_FINDINGS = {
    ("STICKER", "none"): [
        ("page_size", "check.page_size.wrong", "red"),
        ("declared_trim", "check.declared_trim.wrong", "red"),
        ("template_guides", "check.template_guides.present", "red"),
        ("resolution", "check.resolution.low", "red"),
        ("office_origin", "check.office_origin.office", "red"),
        ("colour_mode", "check.colour_mode.rgb", "amber"),
        ("spot_inks", "check.spot_inks.found", "amber"),
        ("cut_path", "check.cut_path.missing", "amber"),
        ("cut_geometry", "check.cut_geometry.filled", "amber"),
        ("cut_margins", "check.cut_margins.tight", "amber"),
        ("raster_flat", "check.raster_flat.layers", "amber"),
        ("fonts", "check.fonts.present", "amber"),
        ("overprint", "check.overprint.on", "amber"),
        ("text_height", "check.text_height.small", "amber"),
        ("filename", "check.filename.diacritics", "amber"),
        ("extension", "check.extension.mismatch", "amber"),
        ("layers", "check.layers.hidden", "amber"),
        ("encryption", "check.encryption.restricted", "amber"),
        ("page_boxes", "check.page_boxes.crop_differs", "info"),
        ("special_inks", "check.special_inks.found", "info"),
        ("palette", "check.palette.found", "info"),
        ("registration_colour", "check.registration_colour.found", "info"),
        ("page_count", "check.page_count.cut_work", "info"),
        ("named_size", "check.named_size.differs", "info"),
        ("orientation", "check.orientation.pdf_rotate", "info"),
        ("annotations", "check.annotations.found", "info"),
        ("transparency", "check.transparency.found", "info"),
        ("pdf_version", "check.pdf_version.v2", "info"),
        ("output_intent", "check.output_intent.declared", "info"),
        ("bit_depth", "check.bit_depth.sixteen", "info"),
    ],
    ("STICKER", "shop"): [
        ("page_size", "check.page_size.wrong", "red"),
        ("declared_trim", "check.declared_trim.wrong", "red"),
        ("template_guides", "check.template_guides.present", "red"),
        ("resolution", "check.resolution.low", "red"),
        ("office_origin", "check.office_origin.office", "red"),
        ("colour_mode", "check.colour_mode.rgb", "red"),
        ("spot_inks", "check.spot_inks.found", "amber"),
        ("cut_path", "check.cut_path.missing", "amber"),
        ("cut_geometry", "check.cut_geometry.filled", "amber"),
        ("cut_margins", "check.cut_margins.tight", "amber"),
        ("raster_flat", "check.raster_flat.layers", "amber"),
        ("overprint", "check.overprint.on", "amber"),
        ("text_height", "check.text_height.small", "amber"),
        ("filename", "check.filename.diacritics", "amber"),
        ("extension", "check.extension.mismatch", "amber"),
        ("layers", "check.layers.hidden", "amber"),
        ("encryption", "check.encryption.restricted", "amber"),
        ("page_boxes", "check.page_boxes.crop_differs", "info"),
        ("special_inks", "check.special_inks.found", "info"),
        ("palette", "check.palette.found", "info"),
        ("registration_colour", "check.registration_colour.found", "info"),
        ("page_count", "check.page_count.cut_work", "info"),
        ("named_size", "check.named_size.differs", "info"),
        ("orientation", "check.orientation.pdf_rotate", "info"),
        ("annotations", "check.annotations.found", "info"),
        ("transparency", "check.transparency.found", "info"),
        ("pdf_version", "check.pdf_version.v2", "info"),
        ("output_intent", "check.output_intent.declared", "info"),
        ("bit_depth", "check.bit_depth.sixteen", "info"),
    ],
    ("BANNER", "none"): [
        ("page_size", "check.page_size.wrong", "red"),
        ("declared_trim", "check.declared_trim.wrong", "red"),
        ("template_guides", "check.template_guides.present", "red"),
        ("resolution", "check.resolution.low", "red"),
        ("office_origin", "check.office_origin.office", "red"),
        ("bleed_coverage", "check.bleed_coverage.short", "amber"),
        ("safe_area", "check.safe_area.intrusion", "amber"),
        ("colour_mode", "check.colour_mode.rgb", "amber"),
        ("spot_inks", "check.spot_inks.found", "amber"),
        ("cut_geometry", "check.cut_geometry.filled", "amber"),
        ("cut_margins", "check.cut_margins.tight", "amber"),
        ("raster_flat", "check.raster_flat.layers", "amber"),
        ("fonts", "check.fonts.present", "amber"),
        ("overprint", "check.overprint.on", "amber"),
        ("page_count", "check.page_count.many", "amber"),
        ("text_height", "check.text_height.small", "amber"),
        ("filename", "check.filename.diacritics", "amber"),
        ("extension", "check.extension.mismatch", "amber"),
        ("layers", "check.layers.hidden", "amber"),
        ("encryption", "check.encryption.restricted", "amber"),
        ("page_boxes", "check.page_boxes.crop_differs", "info"),
        ("special_inks", "check.special_inks.found", "info"),
        ("palette", "check.palette.found", "info"),
        ("registration_colour", "check.registration_colour.found", "info"),
        ("named_size", "check.named_size.differs", "info"),
        ("orientation", "check.orientation.pdf_rotate", "info"),
        ("annotations", "check.annotations.found", "info"),
        ("transparency", "check.transparency.found", "info"),
        ("pdf_version", "check.pdf_version.v2", "info"),
        ("output_intent", "check.output_intent.declared", "info"),
        ("bit_depth", "check.bit_depth.sixteen", "info"),
    ],
    ("BANNER", "shop"): [
        ("page_size", "check.page_size.wrong", "red"),
        ("declared_trim", "check.declared_trim.wrong", "red"),
        ("template_guides", "check.template_guides.present", "red"),
        ("resolution", "check.resolution.low", "red"),
        ("office_origin", "check.office_origin.office", "red"),
        ("colour_mode", "check.colour_mode.rgb", "red"),
        ("bleed_coverage", "check.bleed_coverage.short", "amber"),
        ("safe_area", "check.safe_area.intrusion", "amber"),
        ("spot_inks", "check.spot_inks.found", "amber"),
        ("cut_geometry", "check.cut_geometry.filled", "amber"),
        ("cut_margins", "check.cut_margins.tight", "amber"),
        ("raster_flat", "check.raster_flat.layers", "amber"),
        ("overprint", "check.overprint.on", "amber"),
        ("page_count", "check.page_count.many", "amber"),
        ("text_height", "check.text_height.small", "amber"),
        ("filename", "check.filename.diacritics", "amber"),
        ("extension", "check.extension.mismatch", "amber"),
        ("layers", "check.layers.hidden", "amber"),
        ("encryption", "check.encryption.restricted", "amber"),
        ("page_boxes", "check.page_boxes.crop_differs", "info"),
        ("special_inks", "check.special_inks.found", "info"),
        ("palette", "check.palette.found", "info"),
        ("registration_colour", "check.registration_colour.found", "info"),
        ("named_size", "check.named_size.differs", "info"),
        ("orientation", "check.orientation.pdf_rotate", "info"),
        ("annotations", "check.annotations.found", "info"),
        ("transparency", "check.transparency.found", "info"),
        ("pdf_version", "check.pdf_version.v2", "info"),
        ("output_intent", "check.output_intent.declared", "info"),
        ("bit_depth", "check.bit_depth.sixteen", "info"),
    ],
}


def test_todays_findings_are_pinned_with_and_without_shop_overrides():
    shop = {"fonts": "off", "colour_mode": "red"}
    for (material_name, overrides), golden in GOLDEN_FINDINGS.items():
        material = {"STICKER": STICKER, "BANNER": BANNER}[material_name]
        found = rules.run(_every_rule_facts(), _expected(), material,
                          levels=shop if overrides == "shop" else {})
        assert [(f["id"], f["code"], f["level"]) for f in found] == golden, (material_name, overrides)


# ── The three rules added for the public check (2026-09-02) ─────────────────

def test_small_live_text_is_flagged_and_converted_text_is_not():
    facts = {"page_mm": (1040, 2040), "text_min_height_mm": 6.2}
    finding = _one(rules.run(facts, _expected(), BANNER), "text_height")
    assert finding["level"] == "amber" and finding["code"] == "check.text_height.small"
    assert finding["values"] == {"smallest": "6.2", "floor": "10"}
    assert _one(rules.run({"page_mm": (1040, 2040)}, _expected(), BANNER), "text_height") is None
    tall = _one(rules.run({"page_mm": (1040, 2040), "text_min_height_mm": 12}, _expected(), BANNER),
                "text_height")
    assert tall["level"] == "green"


def test_the_text_floor_is_the_materials_when_it_sets_one():
    facts = {"page_mm": (1040, 2040), "text_min_height_mm": 6.2}
    lenient = dict(BANNER, min_text_mm=5)
    assert _one(rules.run(facts, _expected(), lenient), "text_height")["level"] == "green"


def test_a_job_too_wide_for_the_roll_both_ways_round_is_said_so():
    huge = identify.stamped_geometry(generate.stamp_payload(item.resolve(BANNER, 6000, 7000)))
    finding = _one(rules.run({"page_mm": (6040, 7040)}, huge, BANNER), "split")
    assert finding["level"] == "amber"
    assert finding["values"] == {"netto_w": "6000", "netto_h": "7000", "panels": 4, "roll": "1600"}
    # The customer hears THAT it is welded, never the roll width or the strip count.
    assert "1600" not in finding["title"] + finding["detail"]
    # One long side alone comes off the roll in one piece — nothing to say.
    long_one = identify.stamped_geometry(generate.stamp_payload(item.resolve(BANNER, 1000, 7000)))
    assert _one(rules.run({"page_mm": (1040, 7040)}, long_one, BANNER), "split") is None


ROLL_3200 = dict(BANNER, max_width_mm=3200, bleed_mm=0)
FILM_1370 = dict(STICKER, max_width_mm=1370, bleed_mm=3, safe_mm=3)


@pytest.mark.parametrize("material, size, welded", [
    # The case that found it: 4 x 4 m on a 3.2 m roll is welded, though neither side passes 5 m.
    (ROLL_3200, (4000, 4000), True),
    (ROLL_3200, (3200, 9000), False),                # exactly the roll: one piece
    (ROLL_3200, (3300, 3000), False),                # fits turned: one piece, and nothing said
    # The bleed counts: 1366 mm of film plus 3 mm a side is 1372, over a 1370 mm roll.
    (FILM_1370, (1366, 2000), True),
    (FILM_1370, (1360, 2000), False),
    # No roll is a sheet, and a sheet is never welded — however big.
    (dict(BANNER, max_width_mm=None), (6000, 7000), False),
])
def test_the_check_warns_of_welds_exactly_when_the_generator_announced_them(material, size, welded):
    """One test, asked by both: the template's `panelled` notice and the check's split warning.
    Until 2026-09-30 they disagreed — a 4 x 4 m banner was announced as panelled and then checked
    without a word, because the check wanted over 5 m on BOTH sides."""
    resolved = item.resolve(material, *size)
    announced = "panelled" in [n["code"] for n in resolved["notices"]]
    expected = identify.stamped_geometry(generate.stamp_payload(resolved))
    warned = _one(rules.run({"page_mm": item.page_size_mm(resolved)}, expected, material), "split")
    assert announced is welded
    assert (warned is not None) is welded, warned
    if warned:
        assert warned["values"]["panels"] == resolved["panels"]


def test_the_name_size_is_read_and_reconciled():
    from prepress import named_size
    assert named_size.parse_mm("baner_800x2000mm.pdf") == ((800.0, 2000.0), True)
    assert named_size.parse_mm("plexi 76cm x 37cm.pdf") == ((760.0, 370.0), True)
    assert named_size.parse_mm("flaga 1,5m x 3m.pdf") == ((1500.0, 3000.0), True)
    assert named_size.parse_mm("300x150a.tif") == ((300.0, 150.0), False)
    assert named_size.parse_mm("roll up 85x210 makieta print.tif") == ((85.0, 210.0), False)
    assert named_size.parse_mm("logo.pdf") == (None, False)
    # Bare numbers that only fit the page as centimetres are read as centimetres…
    assert named_size.reconcile((300.0, 150.0), False, (3009.0, 1504.0)) == (3000.0, 1500.0)
    # …a stated unit is never second-guessed, and no match leaves the name as read.
    assert named_size.reconcile((300.0, 150.0), True, (3009.0, 1504.0)) == (300.0, 150.0)
    assert named_size.reconcile((300.0, 150.0), False, (700.0, 900.0)) == (300.0, 150.0)


def test_the_named_size_rule_informs_never_judges():
    ok = _one(rules.run({"page_mm": (1040, 2040), "named_size_mm": [1000, 2000],
                         "named_unit_stated": True}, _expected(), BANNER), "named_size")
    assert ok["level"] == "green"
    rotated = _one(rules.run({"page_mm": (1040, 2040), "named_size_mm": [2000, 1000],
                              "named_unit_stated": True}, _expected(), BANNER), "named_size")
    assert rotated["level"] == "green"
    differs = _one(rules.run({"page_mm": (1040, 2040), "named_size_mm": [800, 2000],
                              "named_unit_stated": True}, _expected(), BANNER), "named_size")
    assert differs["level"] == "info" and differs["code"] == "check.named_size.differs"
    assert differs["values"] == {"named_w": "800", "named_h": "2000", "netto_w": "1000", "netto_h": "2000"}
    assert _one(rules.run({"page_mm": (1040, 2040)}, _expected(), BANNER), "named_size") is None


def test_size_semantics_finishing_oversize_and_two_faces():
    expected = _expected()                           # brutto 1040 x 2040 (20 mm bleed each side)
    def size(page, material=BANNER):
        return _one(rules.run({"page_mm": page}, expected, material), "page_size")
    # A hem's worth bigger is correct, not a size error — and rotated counts too.
    assert size((1240, 2240))["code"] == "check.page_size.finishing"
    assert size((2240, 1240))["level"] == "green"
    # Beyond the allowance: warn, never fail — the difference could still be finishing.
    assert size((2000, 3000))["code"] == "check.page_size.oversize"
    assert size((2000, 3000))["level"] == "amber"
    # Two faces side by side is red, and it wins over the finishing reading.
    two_up = size((2080, 2040))
    assert two_up["code"] == "check.page_size.two_up" and two_up["level"] == "red"
    assert size((1040, 4080))["code"] == "check.page_size.two_up"
    # Cut work has an exact bleed: an oversize plate stays a wrong size.
    assert size((1240, 2240), STICKER)["code"] == "check.page_size.wrong"
    # Undersize is simply wrong — except EXACTLY the finished size, which is "no bleed added".
    assert size((900, 1800))["code"] == "check.page_size.wrong"
    assert size((1000, 2000))["code"] == "check.page_size.no_bleed"
    assert size((2000, 1000))["level"] == "amber"
    # The material's own allowance replaces the default.
    tight = dict(BANNER, finishing_mm=50)
    assert size((1240, 2240), tight)["code"] == "check.page_size.oversize"


def test_a_raster_is_judged_by_its_pixels_at_the_declared_size():
    """A 1000 x 500 px CMYK TIFF declared as a 1000 x 500 mm banner: 25 DPI, CMYK, flat."""
    import io as _io

    from PIL import Image

    from prepress import measure, raster

    image = Image.new("CMYK", (1000, 500), (0, 0, 0, 255))
    holder = _io.BytesIO()
    image.save(holder, format="TIFF", compression="tiff_lzw")
    data = holder.getvalue()
    assert raster.is_raster(data) and raster.page_count(data) == 1
    declared = raster.facts(data, "baner 1000x500.tif")
    assert declared["colour_spaces"] == ["DeviceCMYK"]
    assert declared["raster_alpha"] is False and declared["fonts"] is None
    expected = identify.stamped_geometry(generate.stamp_payload(item.resolve(
        dict(BANNER, bleed_mm=0), 1000, 500)))
    facts = measure.measure(data, expected)
    assert facts["min_dpi"] == 25.4
    assert facts["guides_present"] is None and facts["text_min_height_mm"] is None
    assert max(facts["blank_edges_mm"]) <= 0.5           # solid black reaches every edge
    facts.update({k: v for k, v in declared.items() if k not in ("readable", "reason")})
    facts["page_mm"] = (1000, 500)
    findings = rules.run(facts, expected, BANNER)
    assert _one(findings, "resolution")["level"] == "red"
    assert _one(findings, "raster_flat")["level"] == "green"
    assert _one(findings, "colour_mode")["level"] == "green"
    assert _one(findings, "fonts") is None and _one(findings, "spot_inks") is None
    # An RGBA PNG: RGB is flagged, and the alpha means it was not flattened.
    png = _io.BytesIO()
    Image.new("RGBA", (200, 100), (255, 0, 0, 128)).save(png, format="PNG")
    declared = raster.facts(png.getvalue(), "x.png")
    facts = {"page_mm": (1000, 500), **{k: v for k, v in declared.items() if k not in ("readable", "reason")}}
    findings = rules.run(facts, expected, BANNER)
    assert _one(findings, "raster_flat")["code"] == "check.raster_flat.layers"
    assert _one(findings, "colour_mode")["code"] == "check.colour_mode.rgb"


def _sticker(artwork_inset_pt, die_painter="stroke", spot="Cut"):
    """A 200 x 200 pt page: a filled artwork square, and a die rectangle 20 pt inside the page
    drawn in a `Cut` separation. `artwork_inset_pt` says how far the artwork stops from the page
    edge: 0 bleeds past the die, 20 ends exactly ON the knife."""
    def draw(pdf):
        pdf.setFillColorRGB(0.1, 0.2, 0.8)
        pdf.rect(artwork_inset_pt, artwork_inset_pt, 200 - 2 * artwork_inset_pt,
                 200 - 2 * artwork_inset_pt, stroke=0, fill=1)
        cut = CMYKColorSep(0, 1, 0, 0, spotName=spot)
        pdf.setStrokeColor(cut)
        pdf.setFillColor(cut)
        pdf.setLineWidth(0.5)
        if die_painter == "stroke":
            pdf.rect(20, 20, 160, 160, stroke=1, fill=0)
        else:
            pdf.rect(20, 20, 160, 160, stroke=0, fill=1)
    return _pdf(draw)


def test_the_die_is_measured_and_the_bleed_outside_it_sampled():
    from prepress import die, measure

    found = die.geometry(_sticker(0))
    assert found["colorant"] == "Cut" and found["contours"] == 1 and found["closed"]
    assert not found["filled"]
    assert [round(v) for v in found["size_mm"]] == [56, 56]              # 160 pt
    assert [round(v) for v in found["origin_mm"]] == [7, 7]              # 20 pt from top-left
    assert round(found["length_mm"]) == 226                             # 4 x 160 pt

    material = dict(STICKER, bleed_mm=3, safe_mm=3)
    expected = identify.stamped_geometry(generate.stamp_payload(item.resolve(material, 50, 50)))
    bleeding = measure.measure(_sticker(0), expected)
    assert bleeding["die"]["bare_perimeter"] <= 0.06
    on_the_knife = measure.measure(_sticker(20), expected)
    assert on_the_knife["die"]["bare_perimeter"] > 0.5

    page = {"page_mm": (70.56, 70.56)}
    ok = rules.run({**page, **bleeding}, expected, material)
    assert _one(ok, "cut_margins")["level"] == "green"
    assert _one(ok, "cut_geometry")["code"] == "check.cut_geometry.ok"
    bare = rules.run({**page, **on_the_knife}, expected, material)
    assert _one(bare, "cut_margins")["code"] == "check.cut_margins.bare"
    filled = rules.run({**page, **measure.measure(_sticker(0, "fill"), expected)}, expected, material)
    assert _one(filled, "cut_geometry")["code"] == "check.cut_geometry.filled"
    # A knife drawn in a colour no heuristic knows: nothing found — until the customer names it.
    odd = _sticker(0, spot="Pantone 806 C")
    assert die.geometry(odd) is None
    named = die.geometry(odd, cut_spot="Pantone 806 C")
    assert named and named["colorant"] == "Pantone 806 C"
    facts_named = {**page, **measure.measure(odd, expected, cut_spot="Pantone 806 C"),
                   "spot_names": ["Pantone 806 C"], "cut_spot": "Pantone 806 C"}
    assert _one(rules.run(facts_named, expected, material), "cut_path")["level"] == "green"
    assert _one(rules.run(facts_named, expected, material), "cut_margins")["level"] == "green"
    # No die drawn: neither rule says anything.
    plain = rules.run({**page, **measure.measure(_pdf(lambda p: p.rect(5, 5, 50, 50, fill=1)), expected)},
                      expected, material)
    assert _one(plain, "cut_geometry") is None and _one(plain, "cut_margins") is None


def test_a_page_at_one_to_ten_is_a_scaled_file_not_a_wrong_size():
    expected = _expected()                           # 1000 x 2000 netto, 20 mm bleed → 1040 x 2040
    finding = _one(rules.run({"page_mm": (104, 204)}, expected, BANNER), "page_size")
    assert finding["level"] == "info" and finding["code"] == "check.page_size.scaled"
    assert finding["values"]["scale"] == 10
    rotated_scaled = _one(rules.run({"page_mm": (204, 104)}, expected, BANNER), "page_size")
    assert rotated_scaled["code"] == "check.page_size.scaled"
    wrong = _one(rules.run({"page_mm": (700, 900)}, expected, BANNER), "page_size")
    assert wrong["level"] == "red"


# ── The shop owns the wording ───────────────────────────────────────────────

def test_a_finding_carries_a_code_and_numbers_not_only_a_sentence():
    facts = {"page_mm": (1040, 2040), "fonts": ["Helvetica"], "shows_text": True}
    finding = _one(rules.run(facts, _expected(), BANNER), "fonts")
    assert finding["code"] == "check.fonts.present"
    assert finding["values"] == {"fonts": "Helvetica"}


def test_a_shop_can_reword_a_finding_without_touching_python():
    facts = {"page_mm": (1040, 2040), "fonts": ["Helvetica"], "shows_text": True}
    wording = {"check.fonts.present": "Zamień teksty na krzywe ({fonts})."}
    finding = _one(rules.run(facts, _expected(), BANNER, wording=wording), "fonts")
    assert finding["title"] == "Zamień teksty na krzywe (Helvetica)."


def test_a_finding_with_no_advice_line_gets_an_empty_detail_not_a_code():
    """`check.fonts.ok` has no `.detail`, and printing the code at a customer would be worse than
    printing nothing."""
    finding = _one(rules.run({"page_mm": (1040, 2040), "fonts": [], "shows_text": False},
                             _expected(), BANNER), "fonts")
    assert finding["detail"] == ""


def test_every_default_message_renders_with_the_values_its_rule_supplies():
    """A placeholder nobody fills is a `{like_this}` in a customer's face."""
    facts = {"page_mm": (900, 1800), "fonts": ["X"], "shows_text": True,
             "overprint": True, "pages": 4,
             "has_diacritics": True, "colour_spaces": ["ICCBased(RGB)"],
             "spot_names": ["PANTONE 711 C"], "producer": "Microsoft Word",
             "blank_edges_mm": (9, 0, 0, 0), "safe_intrusion_mm": 4.0, "min_dpi": 20,
             "guides_present": True,
             "declared_boxes_mm": {"trimbox": (980, 1980)}}
    findings = rules.run(facts, _expected(), STICKER)
    assert len(findings) >= 12, [f["id"] for f in findings]
    for finding in findings:
        assert "{" not in finding["title"], finding
        assert "{" not in finding["detail"], finding


# ── The whole loop, on a file that looks like a real return ─────────────────

def _designer_export(netto_mm, dpi, material=BANNER, scale=None):
    """What a competent designer sends back: our page size, full-bleed CMYK artwork at a chosen
    resolution ON THE PAGE, our guides gone, our stamp still on the page."""
    import json

    import pikepdf
    from PIL import Image
    from reportlab.lib.utils import ImageReader

    resolved = item.resolve(material, *netto_mm, scale=scale)
    page_w, page_h = item.page_size_mm(resolved)
    pixels_wide = int(page_w / 25.4 * dpi)
    pixels_high = int(pixels_wide * page_h / page_w)
    raster = Image.new("CMYK", (pixels_wide, pixels_high), (10, 200, 200, 5))
    for x in range(0, pixels_wide, 5):
        for y in range(0, pixels_high, 5):
            raster.putpixel((x, y), (200, 30, 30, 10))
    holder = io.BytesIO()
    raster.save(holder, format="TIFF")
    holder.seek(0)

    buffer = io.BytesIO()
    points = 72 / 25.4
    pdf = canvas.Canvas(buffer, pagesize=(page_w * points, page_h * points))
    pdf.drawImage(ImageReader(holder), 0, 0, width=page_w * points, height=page_h * points)
    pdf.showPage()
    pdf.save()
    with pikepdf.open(io.BytesIO(buffer.getvalue())) as exported:
        exported.pages[0].obj[pikepdf.Name(generate.STAMP_KEY)] = pikepdf.String(
            json.dumps(generate.stamp_payload(resolved), ensure_ascii=False))
        final = io.BytesIO()
        exported.save(final)
        return final.getvalue()


def _verdict(pdf_bytes, material=BANNER, filename="projekt-500x700mm.pdf"):
    from prepress import measure

    expected = identify.stamped_geometry(identify.read_stamp(pdf_bytes)["stamp"])
    facts = dict(measure.measure(pdf_bytes, expected))
    facts["page_mm"] = identify.page_size_mm(pdf_bytes)
    facts["declared_boxes_mm"] = identify.declared_boxes_mm(pdf_bytes)
    facts.update({key: value for key, value in structure.facts(pdf_bytes, filename).items()
                  if key not in ("readable", "reason")})
    return rules.run(facts, expected, material)


def test_a_correct_return_passes_every_single_rule():
    """The calibration test. A rule set that cries wolf on good work is worse than none, and this is
    the only case that proves it does not: real artwork, measured, fourteen rules, no complaints."""
    findings = _verdict(_designer_export((500, 700), dpi=150))
    assert [f["level"] for f in findings] == ["green"] * len(findings), \
        [(f["id"], f["level"], f["title"]) for f in findings if f["level"] != "green"]
    assert {f["id"] for f in findings} >= {"page_size", "bleed_coverage", "safe_area", "resolution",
                                           "colour_mode", "fonts", "template_guides"}


def test_the_same_file_at_a_quarter_of_the_resolution_is_a_hard_error():
    """And nothing else changes, which is what makes the resolution number trustworthy."""
    findings = _verdict(_designer_export((500, 700), dpi=40))
    failed = [(f["id"], f["level"]) for f in findings if f["level"] != "green"]
    assert failed == [("resolution", "red")], failed


def test_a_pdf_drawn_at_one_to_ten_is_judged_at_full_size():
    """300 DPI on a 1:10 page is 30 DPI on the job. The raster path always divided by the scale;
    the PDF path did not, and passed such a file at ten times its real resolution (2026-09-30)."""
    from prepress import measure

    pdf_bytes = _designer_export((1000, 500), dpi=300, scale=10)
    # The placement walk reads the PAGE and nothing below `measure` knows the scale — which is
    # why the division belongs there, once, for rasters and PDFs alike.
    assert structure.min_significant_dpi(structure.placed_images(pdf_bytes)) == 300
    expected = identify.stamped_geometry(identify.read_stamp(pdf_bytes)["stamp"])
    assert expected["scale"] == 10
    facts = measure.measure(pdf_bytes, expected)
    assert facts["min_dpi"] == 30
    assert [p["dpi"] for p in facts["image_placements"]] == [30]
    finding = _one(_verdict(pdf_bytes), "resolution")
    assert finding["level"] == "red" and finding["values"] == {"dpi": "30", "floor": "100"}
    # Still pointed at, in the page's own millimetres — the frame the overlay draws in.
    assert finding["regions"] == [facts["image_placements"][0]["rect_mm"]]
    assert facts["image_placements"][0]["rect_mm"][2] == pytest.approx(104, abs=0.2)


# ── The store keeps all three blocks ────────────────────────────────────────

def test_cut_path_survives_the_form_as_a_real_boolean(tmp_path):
    store = str(tmp_path / "materials.json")
    # A select posts strings; "0" and "" are the two that must not mean "yes".
    materials.save_all([dict(STICKER, cut_path="1"), dict(BANNER, cut_path="0")], store)
    stored = {m["id"]: m["cut_path"] for m in materials.load(store)}
    assert stored == {"naklejka-cieta": True, "banner-frontlit-510": False}


def test_rule_severities_round_trip_and_survive_a_material_save(tmp_path):
    store = str(tmp_path / "materials.json")
    materials.save_all([BANNER], store)
    materials.save_messages({"check.fonts.present": "Na krzywe."}, store)
    materials.save_rule_levels({"fonts": "off", "colour_mode": "red", "bogus": "purple"}, store)
    # An unknown LEVEL is dropped; an unknown RULE is kept, so a downgrade survives a build change.
    assert materials.load_rule_levels(store) == {"fonts": "off", "colour_mode": "red"}

    materials.save_all([BANNER, STICKER], store)
    assert materials.load_rule_levels(store) == {"fonts": "off", "colour_mode": "red"}
    assert materials.load_messages(store) == {"check.fonts.present": "Na krzywe."}
    assert len(materials.load(store)) == 2


# ── Severity per material: `rule_levels` lives inside the material ──────────

def test_a_materials_rule_levels_round_trip_and_clean_like_the_shop_block(tmp_path):
    store = str(tmp_path / "materials.json")
    stored = materials.upsert(dict(BANNER, rule_levels={"fonts": "RED ", "x": "purple",
                                                         "bogus_rule": "off"}), store)
    # An unknown LEVEL is dropped, an unknown RULE kept, exactly as in the shop block.
    assert stored["rule_levels"] == {"fonts": "red", "bogus_rule": "off"}
    assert materials.get(BANNER["id"], store)["rule_levels"] == {"fonts": "red", "bogus_rule": "off"}


def test_a_material_save_without_rule_levels_keeps_the_stored_map(tmp_path):
    """A tab opened before the upgrade, or any caller that does not know the field, cannot wipe it."""
    store = str(tmp_path / "materials.json")
    materials.upsert(dict(BANNER, rule_levels={"fonts": "red"}), store)
    materials.upsert(dict(BANNER, notes="edited"), store)
    assert materials.get(BANNER["id"], store)["rule_levels"] == {"fonts": "red"}
    assert materials.get(BANNER["id"], store)["notes"] == "edited"


def test_an_empty_rule_levels_map_clears_it_and_is_left_out_of_the_file(tmp_path):
    store = tmp_path / "materials.json"
    materials.upsert(dict(BANNER, rule_levels={"fonts": "red"}), str(store))
    materials.upsert(dict(BANNER, rule_levels={}), str(store))
    assert "rule_levels" not in materials.get(BANNER["id"], str(store))
    assert "rule_levels" not in store.read_text(encoding="utf-8")


def test_rule_levels_that_are_not_an_object_are_refused_not_stored_as_empty(tmp_path):
    store = str(tmp_path / "materials.json")
    materials.upsert(dict(BANNER, rule_levels={"fonts": "red"}), store)
    for bad in ("red", ["fonts"], None, 3):
        with pytest.raises(materials.MaterialError, match="rule_levels must be an object"):
            materials.upsert(dict(BANNER, rule_levels=bad), store)
    assert materials.get(BANNER["id"], store)["rule_levels"] == {"fonts": "red"}


def test_rule_levels_survive_reorder_the_shop_block_save_and_die_with_the_material(tmp_path):
    store = str(tmp_path / "materials.json")
    materials.save_all([dict(BANNER, rule_levels={"fonts": "red"}), STICKER], store)
    materials.reorder_materials([STICKER["id"], BANNER["id"]], store)
    materials.save_rule_levels({"colour_mode": "off"}, store)
    assert materials.get(BANNER["id"], store)["rule_levels"] == {"fonts": "red"}
    assert materials.load_rule_levels(store) == {"colour_mode": "off"}
    assert materials.remove(BANNER["id"], store)
    assert materials.get(BANNER["id"], store) is None
    assert "fonts" not in (tmp_path / "materials.json").read_text(encoding="utf-8")


def test_a_store_without_rule_levels_is_saved_back_without_the_key(tmp_path):
    import json

    store = tmp_path / "materials.json"
    store.write_text(json.dumps({"version": 1, "materials": [BANNER, STICKER]}), encoding="utf-8")
    materials.save_all(materials.load(str(store), force=True), str(store))
    assert "rule_levels" not in store.read_text(encoding="utf-8")


def test_effective_levels_lay_the_materials_own_choice_over_the_shops(tmp_path):
    store = str(tmp_path / "materials.json")
    materials.save_all([dict(BANNER, rule_levels={"fonts": "off", "colour_mode": "red"}), STICKER],
                       store)
    materials.save_rule_levels({"fonts": "red", "colour_mode": "off", "overprint": "info"}, store)
    banner, sticker = materials.get(BANNER["id"], store), materials.get(STICKER["id"], store)
    # The material wins whole, both ways round: off over red, red over off.
    assert materials.effective_levels(banner, store) == {"fonts": "off", "colour_mode": "red",
                                                          "overprint": "info"}
    assert materials.effective_levels(sticker, store) == materials.load_rule_levels(store)
    assert materials.effective_levels(None, store) == materials.load_rule_levels(store)
    # A copy: laying levels over the shop's must never edit the shop's map.
    materials.effective_levels(banner, store)["fonts"] = "amber"
    assert materials.load_rule_levels(store)["fonts"] == "red"


def test_white_ink_is_red_info_or_absent_by_material_and_the_shop_never_overrules_a_material(tmp_path):
    """The plan's worked example, on the real `special_inks` rule."""
    store = str(tmp_path / "materials.json")
    white_foil = dict(BANNER, id="folia-biala", name="Folia biała", rule_levels={"special_inks": "red"})
    mesh = dict(BANNER, id="mesh", name="Mesh", rule_levels={"special_inks": "off"})
    banner = dict(BANNER, id="baner", name="Baner")
    materials.save_all([white_foil, banner, mesh], store)
    facts = {"page_mm": (1040, 2040), "spot_names": ["White"], "special_inks": ["White"]}

    def special(material_id):
        material = materials.get(material_id, store)
        found = rules.run(facts, _expected(), material,
                          levels=materials.effective_levels(material, store))
        return _one(found, "special_inks"), rules.summarise(found)

    finding, summary = special("folia-biala")
    assert finding["level"] == "red" and summary.startswith("BŁĘDY")
    finding, summary = special("baner")
    assert finding["level"] == "info" and not summary.startswith(("BŁĘDY", "UWAGI"))
    assert special("mesh")[0] is None

    materials.save_rule_levels({"special_inks": "amber"}, store)
    assert special("folia-biala")[0]["level"] == "red"          # the material wins
    assert special("baner")[0]["level"] == "amber"              # inherits the shop
    assert special("mesh")[0] is None


def test_a_raised_rule_keeps_its_neutral_info_lines_grey_and_off_still_hides_them():
    """"Wykrojnik Cut 50x50 mm" and "nie sprawdziliśmy rozdzielczości" are facts, not findings: raising
    the rule to red must not paint them red (decided 2026-11-19)."""
    good_die = {"colorant": "Cut", "origin_mm": (10, 10), "size_mm": (50, 50), "page_mm": (70, 70),
                "length_mm": 200, "contours": 1, "closed": True, "filled": False,
                "bare_perimeter": 0.0}
    facts = {"page_mm": (1040, 2040), "die": good_die}          # no min_dpi measured
    for rule_id, code in (("cut_geometry", "check.cut_geometry.ok"),
                          ("resolution", "check.resolution.unmeasured")):
        plain = [f for f in rules.run(facts, _expected(), STICKER) if f["code"] == code]
        assert [f["level"] for f in plain] == ["info"], code
        raised = [f for f in rules.run(facts, _expected(), STICKER, levels={rule_id: "red"})
                  if f["code"] == code]
        assert [f["level"] for f in raised] == ["info"], code
        assert not [f for f in rules.run(facts, _expected(), STICKER, levels={rule_id: "off"})
                    if f["code"] == code], code
    # A real failure of the same rule is still raised.
    filled = dict(facts, die=dict(good_die, filled=True))
    raised = rules.run(filled, _expected(), STICKER, levels={"cut_geometry": "red"})
    assert _one(raised, "cut_geometry")["level"] == "red"


def test_every_neutral_code_is_a_message_that_exists():
    for code in rules.NEUTRAL_CODES:
        assert code in messages.CHECK_MESSAGES, code


def test_a_stored_split_threshold_from_before_the_roll_rule_is_ignored_and_dropped(tmp_path):
    """`split_over_mm` meant "over this on BOTH sides". The roll width decides now, and a store
    written before 2026-09-30 still carries the old number on every roll material."""
    import json

    store = tmp_path / "materials.json"
    store.write_text(json.dumps({"version": 1, "materials": [dict(BANNER, split_over_mm=5000)]}),
                     encoding="utf-8")
    loaded = materials.load(str(store), force=True)
    assert "split_over_mm" not in loaded[0]
    materials.save_all(loaded, str(store))
    assert "split_over_mm" not in store.read_text(encoding="utf-8")


@pytest.mark.parametrize("level", ["off", "info", "amber", "red"])
def test_every_offered_severity_is_actually_accepted(level, tmp_path):
    store = str(tmp_path / "materials.json")
    materials.save_all([BANNER], store)
    assert materials.save_rule_levels({"fonts": level}, store) == {"fonts": level}


def _arrow_sticker(size_pt=200):
    """The KTW arrow file's shape, authored: a die rectangle stroked in Cut over a WHITE fill, the
    same rectangle stroked once more, and an open-ended outline whose ends meet. One drawing tool
    exports every die like this (2026-09-03)."""
    def draw(pdf):
        cut = CMYKColorSep(0, 1, 0, 0, spotName="Cut")
        pdf.setStrokeColor(cut)
        pdf.setFillColorCMYK(0, 0, 0, 0)
        pdf.setLineWidth(0.5)
        pdf.rect(2, 2, size_pt - 4, size_pt - 4, stroke=1, fill=1)
        pdf.rect(2, 2, size_pt - 4, size_pt - 4, stroke=1, fill=0)
        path = pdf.beginPath()
        path.moveTo(50, 50)
        path.lineTo(150, 50)
        path.lineTo(100, 150)
        path.lineTo(50, 50)                          # back to the start, never `close()`d
        pdf.drawPath(path, stroke=1, fill=0)
    return _pdf(draw)


def test_a_white_fill_under_the_die_is_not_a_filled_die_and_twins_count_once():
    from prepress import die

    found = die.geometry(_arrow_sticker())
    assert not found["filled"], "the fill is white, only the stroke is in the knife colour"
    assert found["closed"], "a path that returns to its start is closed"
    assert found["contours"] == 2, "the twin rectangle is the same knife path"
    assert round(found["length_mm"]) == round((4 * 196 + 100 + 2 * (50 ** 2 + 100 ** 2) ** 0.5) / 72 * 25.4)


def test_cut_work_accepts_a_page_between_finished_and_finished_plus_bleed():
    material = dict(STICKER, bleed_mm=3, safe_mm=3)
    expected = identify.stamped_geometry(generate.stamp_payload(item.resolve(material, 50, 50)))
    die = {"colorant": "Cut", "origin_mm": (0.5, 0.5), "size_mm": (50, 50), "page_mm": (51, 51),
           "length_mm": 200, "contours": 1, "closed": True, "filled": False, "bare_perimeter": 0.0}
    facts = {"page_mm": (50.9, 50.9), "blank_edges_mm": [25.5, 25.5, 25.5, 25.5],
             "safe_intrusion_mm": 6.0, "die": die}
    findings = rules.run(facts, expected, material)
    assert _one(findings, "page_size")["code"] == "check.page_size.no_bleed"      # 0.9 mm growth
    assert _one(findings, "bleed_coverage") is None, "the knife, not the page edge, is judged"
    assert _one(findings, "safe_area") is None, "the die line sits in the ring by definition"
    # 56 x 56 is the template's own brutto and reads "ok"; a plate grown by 2 mm a side is the
    # other correct way to add bleed, and gets its own sentence.
    with_bleed = rules.run({**facts, "page_mm": (54, 54)}, expected, material)
    assert _one(with_bleed, "page_size")["code"] == "check.page_size.with_bleed"
    assert _one(with_bleed, "page_size")["level"] == "green"
    wrong = rules.run({**facts, "page_mm": (70, 70)}, expected, material)
    assert _one(wrong, "page_size")["code"] == "check.page_size.wrong"
    # Without a die the page-edge rules speak again.
    no_die = rules.run({k: v for k, v in facts.items() if k != "die"}, expected, material)
    assert _one(no_die, "bleed_coverage") is not None and _one(no_die, "safe_area") is not None


def test_a_die_hugging_the_page_edge_is_too_tight_not_unmeasured():
    """A 150 x 100 die on a 151.2 x 101.2 page: the bleed sample falls off the page, but the
    verdict is known — under 3 mm of file beyond the knife on every side (2026-09-03)."""
    material = dict(STICKER, bleed_mm=3, safe_mm=3)
    expected = identify.stamped_geometry(generate.stamp_payload(item.resolve(material, 150, 100)))
    die = {"colorant": "Cut", "origin_mm": (0.25, 0.96), "size_mm": (150, 100),
           "page_mm": (151.21, 101.21), "length_mm": 500, "contours": 1, "closed": True,
           "filled": False, "bare_perimeter": None}
    finding = _one(rules.run({"page_mm": (151.21, 101.21), "die": die}, expected, material),
                   "cut_margins")
    assert finding["code"] == "check.cut_margins.tight" and finding["level"] == "amber"
    assert "z lewej 0.2 mm" in finding["title"] or "z lewej 0.3 mm" in finding["title"]
    # Comfortably inside the page the same None stays honest: unmeasured.
    roomy = {**die, "origin_mm": (10, 10), "page_mm": (170, 120)}
    assert _one(rules.run({"page_mm": (170, 120), "die": roomy}, expected, material),
                "cut_margins")["code"] == "check.cut_margins.unmeasured"


def test_page_geometry_is_weighed_at_the_scale_the_page_is_drawn():
    """A 1000 x 500 cut banner at 1:10: knife 2.5 page-mm in (25 mm, past the 20 mm bleed) and a
    TrimBox on the finished size. The page's scale is the one the check measured it at
    (`measured_scale`), else the stamp's — and taken as 1:1, the same page is too tight a cut and
    a wrong trim, which is what the material-and-size road used to say (2026-09-30)."""
    at_ten = identify.stamped_geometry(generate.stamp_payload(item.resolve(STICKER, 1000, 500,
                                                                           scale=10)))
    at_one = identify.stamped_geometry(generate.stamp_payload(item.resolve(STICKER, 1000, 500)))
    die = {"colorant": "Cut", "origin_mm": (2.5, 2.5), "size_mm": (99.0, 49.0),
           "page_mm": (104.0, 54.0), "length_mm": 296, "contours": 1, "closed": True,
           "filled": False, "bare_perimeter": 0.0}
    facts = {"page_mm": (104.0, 54.0), "die": die,
             "declared_boxes_mm": {"mediabox": (104.0, 54.0), "trimbox": (100.0, 50.0)}}
    for expected, measured in ((at_ten, {}), (at_one, {"measured_scale": 10})):
        findings = rules.run({**facts, **measured}, expected, STICKER)
        assert _one(findings, "cut_margins")["level"] == "green"
        trim = _one(findings, "declared_trim")
        assert trim["level"] == "green" and (trim["values"]["trim_w"], trim["values"]["trim_h"]) == (
            "1000", "500")
        knife = _one(findings, "cut_geometry")["values"]
        assert (knife["cut_w"], knife["cut_h"], knife["length"]) == ("990", "490", "2.96 m")
    as_one_to_one = rules.run(facts, at_one, STICKER)
    assert _one(as_one_to_one, "cut_margins")["code"] == "check.cut_margins.tight"
    assert _one(as_one_to_one, "declared_trim")["level"] == "red"
    knife = _one(as_one_to_one, "cut_geometry")["values"]
    assert (knife["cut_w"], knife["cut_h"], knife["length"]) == ("99", "49", "296 mm")


BOARD = dict(STICKER, id="plansza-cieta", name="Plansza cięta", bleed_mm=5, safe_mm=10)


def _cut_board(scale, stops_on_the_knife=False, bare_side=None):
    """A 1000 x 500 mm board with a 5 mm bleed, drawn at 1:`scale`: the knife on the finished size,
    the artwork out to every page edge — or stopping ON the knife along the right side, or, on
    `bare_side`, between the knife and the page edge from 10 % to 90 % of that side's length."""
    pt = 72 / 25.4
    bleed, width, height = 5 / scale, 1010 / scale, 510 / scale
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(width * pt, height * pt))
    pdf.setFillColorRGB(0.2, 0.4, 0.8)
    pdf.rect(0, 0, (width - bleed if stops_on_the_knife else width) * pt, height * pt,
             stroke=0, fill=1)
    pdf.setFillColorRGB(1, 1, 1)
    if bare_side == "top":
        pdf.rect(0.1 * width * pt, (height - bleed) * pt, 0.8 * width * pt, bleed * pt,
                 stroke=0, fill=1)
    elif bare_side == "right":
        pdf.rect((width - bleed) * pt, 0.1 * height * pt, bleed * pt, 0.8 * height * pt,
                 stroke=0, fill=1)
    pdf.setStrokeColor(CMYKColorSep(0, 1, 0, 0, spotName="Cut"))
    pdf.setLineWidth(0.5)
    pdf.rect(bleed * pt, bleed * pt, (width - 2 * bleed) * pt, (height - 2 * bleed) * pt,
             stroke=1, fill=0)
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


@pytest.mark.parametrize("scale", [1, 10])
def test_a_small_bleed_around_the_knife_is_sampled_at_any_scale(scale):
    """5 mm of bleed is half a page-millimetre at 1:10 — one pixel of the render — and the sample
    outside the knife was floored at 1 page-mm, 10 mm of job: past the page edge, so a good file
    and one whose artwork stops on the knife both came back "unmeasured" (2026-09-30)."""
    from prepress import measure

    expected = identify.stamped_geometry(generate.stamp_payload(item.resolve(BOARD, 1000, 500,
                                                                             scale=scale)))
    page = {"page_mm": (1010 / scale, 510 / scale)}
    good = rules.run({**page, **measure.measure(_cut_board(scale, False), expected)},
                     expected, BOARD)
    assert _one(good, "cut_margins")["code"] == "check.cut_margins.ok"
    bare = rules.run({**page, **measure.measure(_cut_board(scale, True), expected)},
                     expected, BOARD)
    assert _one(bare, "cut_margins")["code"] == "check.cut_margins.bare"


@pytest.mark.parametrize("side, share", [("top", 0.8 * 1000 / 3000), ("right", 0.8 * 500 / 3000)])
@pytest.mark.parametrize("scale", [1, 10])
def test_artwork_stopping_on_the_knife_along_a_side_is_caught(scale, side, share):
    """Artwork stopping ON the knife along 80 % of a side but reaching past it at the corners. A
    rectangle was sampled at its four corners only, so this passed green on every side; the right
    and bottom sides of a knife exactly a bleed from the edge were not sampled at all (2026-10-01).
    The share is now of the perimeter: 800 of 3000 mm on the top, 400 on the right."""
    from prepress import measure

    expected = identify.stamped_geometry(generate.stamp_payload(item.resolve(BOARD, 1000, 500,
                                                                             scale=scale)))
    facts = measure.measure(_cut_board(scale, bare_side=side), expected)
    assert facts["die"]["bare_perimeter"] == pytest.approx(share, abs=0.02)
    finding = _one(rules.run({"page_mm": (1010 / scale, 510 / scale), **facts}, expected, BOARD),
                   "cut_margins")
    assert finding["code"] == "check.cut_margins.bare"
