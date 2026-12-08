import subprocess
import sys
from pathlib import Path

import pytest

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


@pytest.mark.parametrize("path", ["engine/src/airlock_engine/contract.py", "engine/src/airlock_engine/templates/build.sh",
                                  "engine/src/airlock_engine/prompts/implement.md", "docs/project-contract.md"])
@pytest.mark.parametrize("word", ["Python", "pip", "uv", "Rust", "cargo", "crates", "npm", "Node", "Maven", "golang"])
def test_the_contract_the_templates_and_the_prompts_name_no_language_or_package_manager(tmp_path, path, word):
    proc = run(repo(tmp_path, {path: f"install it with {word} first\n"}))
    assert proc.returncode == 1
    assert proc.stdout.splitlines() == [f"{path}:1: names '{word}': the project contract must not name a language"]


def test_a_language_s_name_elsewhere_is_no_business_of_the_check(tmp_path):
    proc = run(repo(tmp_path, {"images/Dockerfile": "RUN uv python install 3.14\n",
                               "engine/src/airlock_engine/contract.py": "# the groups of rules, uvula, nodes\n"}))
    assert proc.returncode == 0


MIT = ("MIT License\n\nCopyright (c) 2026 Andy Floyd\n\nPermission is hereby granted, free of charge, to any person "
       "obtaining a copy\nof this software and associated documentation files (the \"Software\"), to deal\n")


def test_the_licence_file_is_clean(tmp_path):
    proc = run(repo(tmp_path, {"LICENSE": MIT}))
    assert proc.returncode == 0, proc.stdout


def test_the_readme_may_name_the_mit_licence_and_its_file(tmp_path):
    proc = run(repo(tmp_path, {"README.md": "Released under the MIT License; see LICENSE.\n"}))
    assert proc.returncode == 0, proc.stdout


@pytest.mark.parametrize(("files", "reported"), [
    ({"docs/licence-notes.md": "x\n"}, "docs/licence-notes.md: file name"),
    ({"a.md": "the license server\n"}, "a.md:1: mentions 'license'"),
    ({"a.md": "see LICENSES\n"}, "a.md:1: mentions 'LICENSE'"),
])
def test_other_mentions_of_a_licence_are_still_reported(tmp_path, files, reported):
    proc = run(repo(tmp_path, files))
    assert proc.returncode == 1
    assert reported in proc.stdout.splitlines()


NOTEBOOK = "https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md"


def test_a_link_into_the_notebook_may_name_the_demo_in_its_address(tmp_path):
    proc = run(repo(tmp_path, {"README.md": f"See [the findings]({NOTEBOOK}#the-runs).\n"}))
    assert proc.returncode == 0, proc.stdout


@pytest.mark.parametrize("line", [f"[the licence findings]({NOTEBOOK})",
                                  "https://github.com/floyda/licence-spec",
                                  "https://github.com/floyda/airlock-lab-licence/x",
                                  "https://github.com/floyda/airlock-labx licence",
                                  f'<a href="{NOTEBOOK}">licence</a>',
                                  f'PAGES = ["{NOTEBOOK}","licence"]',
                                  "https://github.com/floyda/airlock-lab/../licence-spec",
                                  "[ok](https://github.com/floyda/airlock-lab/blob/main/docs/x.md]licence",
                                  "| https://github.com/floyda/airlock-lab/blob/main/docs/x.md|licence |",
                                  "`https://github.com/floyda/airlock-lab/blob/main/docs/x.md`licence",
                                  "https://github.com/floyda/airlock-lab/blob/main/docs/x.md,licence"])
def test_the_text_of_a_notebook_link_and_other_addresses_are_still_checked(tmp_path, line):
    proc = run(repo(tmp_path, {"README.md": line + "\n"}))
    assert proc.returncode == 1
    assert proc.stdout.startswith("README.md:1: mentions")


def test_a_notebook_address_is_excused_only_in_a_page(tmp_path):
    proc = run(repo(tmp_path, {"code.py": 'x = "https://github.com/floyda/airlock-lab/blob/main/docs/x.md/issuer"\n'}))
    assert proc.stdout.splitlines() == ["code.py:1: mentions 'issuer'"]
