"""The check page's batch rows (prepress/static/batch-pages.js) are JavaScript; their assertions live in
tests/batch_pages.test.js and run under Node. This wrapper runs them from pytest, and skips where Node is not
installed rather than failing a Python-only machine.

Run: python -m pytest tests/test_batch_pages_js.py -q
"""
import os
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))


def test_the_batch_page_rows_under_node():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is not installed; the JavaScript tests need it")
    result = subprocess.run([node, os.path.join(HERE, "batch_pages.test.js")],
                            capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stderr or result.stdout
    assert "batch_pages: ok" in result.stdout
