"""pytest imports test files by base name, so two with the same name in different packages cannot run together,
and a test that imports `conftest` by name gets whichever package's conftest was loaded first."""
import re
import subprocess
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IMPORTS_CONFTEST = re.compile(r"^\s*(from\s+conftest\s+import|import\s+conftest\b)", re.M)


def modules() -> list[Path]:
    """Test files and the modules beside them that tests import; conftest.py is pytest's own."""
    listed = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "*.py"],
                            cwd=ROOT, check=True, capture_output=True, text=True).stdout.split()
    return [Path(each) for each in listed
            if ("tests" in Path(each).parts[:-1] or Path(each).name.startswith("test_"))
            and Path(each).name not in ("conftest.py", "__init__.py")]


def test_no_two_test_modules_share_a_base_name():
    found: dict[str, list[str]] = defaultdict(list)
    for path in modules():
        found[path.name].append(str(path))
    assert {name: paths for name, paths in found.items() if len(paths) > 1} == {}


def test_no_test_module_imports_conftest():
    assert [str(path) for path in modules() if IMPORTS_CONFTEST.search((ROOT / path).read_text())] == []
