"""The admin's severity-control wording (prepress/static/rule-levels.js) is JavaScript; its assertions live in
tests/rule_levels.test.js and run under Node. This wrapper runs them from pytest, and skips where Node is
not installed rather than failing a Python-only machine.

Run: python -m pytest tests/test_rule_levels.py -q
"""
import os
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))


def test_the_rule_level_wording_under_node():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is not installed; the JavaScript tests need it")
    result = subprocess.run([node, os.path.join(HERE, "rule_levels.test.js")],
                            capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stderr or result.stdout
    assert "rule_levels: ok" in result.stdout
