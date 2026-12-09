"""The script of every page must parse: a syntax error leaves the page blank, and no Python test sees it."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGES = sorted((Path(__file__).parent.parent / "vpp").glob("*.html"))


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to parse JavaScript")
@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.name)
def test_the_script_of_the_page_parses(page, tmp_path):
    text = page.read_text(encoding="utf-8")
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", text, re.S)
    assert scripts
    source = tmp_path / "page.js"
    source.write_text("\n".join(scripts).replace("__DATA__", "{}").replace("__HOOK__", "null"), encoding="utf-8")
    done = subprocess.run([shutil.which("node"), "--check", str(source)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
