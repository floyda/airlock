"""pytest imports test files by base name, so two with the same name in different packages cannot run together."""
import subprocess
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_no_two_test_modules_share_a_base_name():
    listed = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "*.py"],
                            cwd=ROOT, check=True, capture_output=True, text=True).stdout.split()
    # Test files and the modules beside them that tests import; conftest.py is pytest's own and is never imported.
    modules = [Path(each) for each in listed
               if ("tests" in Path(each).parts[:-1] or Path(each).name.startswith("test_"))
               and Path(each).name not in ("conftest.py", "__init__.py")]
    found: dict[str, list[str]] = defaultdict(list)
    for path in modules:
        found[path.name].append(str(path))
    assert {name: paths for name, paths in found.items() if len(paths) > 1} == {}
