import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import pytest


@pytest.fixture(autouse=True)
def _own_history(tmp_path, monkeypatch):
    """The note of videos worked on goes to the test's folder, not the user's."""
    monkeypatch.setenv("VPP_HOME", str(tmp_path / ".vpp-home"))
