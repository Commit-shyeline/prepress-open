"""PDFium must never be entered by two threads at once: that ends the whole server process.

The public service runs 8 Waitress threads. On 2026-12-11 a burst of /model pages put two of them
inside pdfium.dll together and Windows killed the process (0xc0000409). A crash cannot be asserted
from inside the process it kills, so this hammers the real entry points from many threads: without
`PDFIUM_LOCK` the run dies, with it every call returns.
"""
import io
from concurrent.futures import ThreadPoolExecutor

from reportlab.pdfgen import canvas

from prepress import from_template, identify, measure, shape

THREADS = 8
ROUNDS_PER_THREAD = 12


def _page_with_text():
    holder = io.BytesIO()
    pdf = canvas.Canvas(holder, pagesize=(600, 400))
    pdf.setFont("Helvetica", 24)
    pdf.drawString(40, 200, "prepress-open:AbCd1234 sample lettering")
    pdf.rect(20, 20, 560, 360, stroke=1, fill=0)
    pdf.save()
    return holder.getvalue()


def _every_pdfium_entry_point(pdf_bytes):
    array, _scale = measure._render(pdf_bytes, 0)
    return (array.shape[0] > 0,
            measure._text_min_height_mm(pdf_bytes, 0, 1) is not None,
            shape.render_preview(pdf_bytes).startswith(b"\x89PNG"),
            identify.printed_token(pdf_bytes) == "AbCd1234",
            len(from_template._text_boxes_mm(pdf_bytes)) > 0)


def test_pdfium_entry_points_survive_many_threads():
    pdf_bytes = _page_with_text()
    with ThreadPoolExecutor(max_workers=THREADS) as pool:
        results = list(pool.map(_every_pdfium_entry_point,
                                [pdf_bytes] * (THREADS * ROUNDS_PER_THREAD)))
    assert all(all(result) for result in results)
