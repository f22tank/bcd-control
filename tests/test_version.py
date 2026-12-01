from pathlib import Path

from bcdcontrol import __version__


def test_version_matches_version_file() -> None:
    assert (Path(__file__).parents[1] / "VERSION").read_text().strip() == __version__
