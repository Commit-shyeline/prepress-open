"""prepress-open — the print shop issues the template, then checks the artwork against it."""
import threading

__version__ = "0.1.0.dev0"

# PDFium is not thread-safe: two server threads inside pdfium.dll at once end the whole process
# (0xc0000409, seen 2026-12-11). Every pypdfium2 use, from opening the document to closing it,
# holds this lock.
PDFIUM_LOCK = threading.RLock()
