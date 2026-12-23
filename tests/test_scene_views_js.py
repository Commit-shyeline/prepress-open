"""Which views „Pobierz obraz (PNG)" composes (prepress/static/scene-views.js) is JavaScript; the assertions
live in tests/scene_views.test.js and run under Node. This wrapper runs them from pytest, and skips where
Node is not installed rather than failing a Python-only machine.

Run: python -m pytest tests/test_scene_views_js.py -q
"""
import os
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))


def test_the_scene_views_under_node():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is not installed; the JavaScript tests need it")
    result = subprocess.run([node, os.path.join(HERE, "scene_views.test.js")],
                            capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stderr or result.stdout
    assert "scene views: 1 / 2 / 4" in result.stdout
