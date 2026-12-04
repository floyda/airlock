import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).with_name("check_generic.py")


def run(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), str(root)], capture_output=True, text=True)


def repo(tmp_path: Path, files: dict[str, str]) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


def test_clean_repo_passes(tmp_path):
    proc = run(repo(tmp_path, {"a.md": "a generic harness\n"}))
    assert proc.returncode == 0


def test_banned_words_are_reported_with_file_and_line(tmp_path):
    proc = run(repo(tmp_path, {"docs/a.md": "fine\nthe License file\n", "b.py": "ISSUER = 1\n"}))
    assert proc.returncode == 1
    assert "docs/a.md:2" in proc.stdout
    assert "b.py:1" in proc.stdout


def test_banned_word_in_a_file_name_is_reported(tmp_path):
    proc = run(repo(tmp_path, {"entitlement.txt": "x\n"}))
    assert proc.returncode == 1
    assert "entitlement.txt" in proc.stdout


def test_the_real_repo_is_clean():
    assert run(SCRIPT.parents[1]).returncode == 0
