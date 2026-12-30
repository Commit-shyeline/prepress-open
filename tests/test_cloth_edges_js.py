"""How a flag's edges follow its cloth (prepress/static/cloth-edges.js) is JavaScript; the assertions live in
tests/cloth_edges.test.js and run under Node. This wrapper runs them from pytest, and skips where Node is not
installed rather than failing a Python-only machine.

Run: python -m pytest tests/test_cloth_edges_js.py -q
"""
import os
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))


def test_the_cloth_edges_under_node():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is not installed; the JavaScript tests need it")
    result = subprocess.run([node, os.path.join(HERE, "cloth_edges.test.js")],
                            capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stderr or result.stdout
    assert "cloth edges" in result.stdout
