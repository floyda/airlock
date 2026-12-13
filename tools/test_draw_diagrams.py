import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("draw_diagrams.py")
ROOT = SCRIPT.parents[1]
NAMES = ["overview", "factory", "zones", "ticket-path", "crossing", "hand-back", "agreement", "where-it-runs"]
FILES = [f"{name}-{theme}.svg" for name in NAMES for theme in ("light", "dark")]
SVG = "{http://www.w3.org/2000/svg}"

sys.path.insert(0, str(SCRIPT.parent))
import draw_diagrams  # noqa: E402
from check_generic import BANNED  # noqa: E402


def test_the_generator_reproduces_the_committed_images(tmp_path):
    subprocess.run([sys.executable, str(SCRIPT), str(tmp_path)], check=True)
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted(FILES)
    for name in FILES:
        assert (tmp_path / name).read_bytes() == (ROOT / "docs/img" / name).read_bytes(), name


@pytest.mark.parametrize("name", FILES)
def test_each_image_is_a_self_contained_accessible_svg(name):
    text = (ROOT / "docs/img" / name).read_text(encoding="utf-8")
    root = ET.fromstring(text)
    assert root.tag == SVG + "svg"
    assert root.get("role") == "img"
    assert len(root.get("viewBox").split()) == 4
    assert root.find(SVG + "title").text.strip()
    tags = {element.tag for element in root.iter()}
    assert SVG + "script" not in tags and SVG + "foreignObject" not in tags
    for element in root.iter():
        for key, value in element.attrib.items():
            if key.endswith("href"):
                assert value.startswith("#"), (key, value)
    assert "url(http" not in text and "@import" not in text
    assert not BANNED.search(text)


@pytest.mark.parametrize("diagram", draw_diagrams.DIAGRAMS, ids=lambda diagram: diagram.name)
def test_nothing_overlaps_and_nothing_runs_through_a_box_or_a_label(diagram):
    assert draw_diagrams.problems(diagram) == []
