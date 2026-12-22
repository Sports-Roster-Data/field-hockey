import sys
from pathlib import Path

import pytest

# Make src/ and editor/ importable in tests
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'editor'))


@pytest.fixture(autouse=True)
def corrections_dir(tmp_path, monkeypatch):
    """Keep tests away from the repository's real corrections."""
    import roster_corrections

    directory = tmp_path / 'corrections'
    monkeypatch.setattr(roster_corrections, 'CORRECTIONS_DIR', directory)
    return directory
