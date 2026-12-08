import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("check_docs.py")


def run(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), str(root)], capture_output=True, text=True)


def repo(tmp_path: Path, files: dict[str, str]) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


README = """# Title

See [the guide](docs/guide.md), [a page not written](docs/missing.md),
[a section](docs/guide.md#how-it-works), [no such section](docs/guide.md#nowhere)
and [the web](https://example.com/missing.md).

```
[in a fence](docs/fenced.md)
```
"""


def test_only_the_missing_file_and_the_missing_anchor_are_reported(tmp_path):
    proc = run(repo(tmp_path, {"README.md": README, "docs/guide.md": "# Guide\n\n## How it works\n"}))
    assert proc.returncode == 1
    assert proc.stdout.splitlines() == ["README.md:3: no file docs/missing.md",
                                        "README.md:4: no heading #nowhere in docs/guide.md"]


def test_clean_docs_pass(tmp_path):
    proc = run(repo(tmp_path, {"README.md": "[guide](docs/guide.md)\n", "docs/guide.md": "# Guide\n"}))
    assert proc.returncode == 0
    assert proc.stdout == "check_docs: clean\n"


@pytest.mark.parametrize("link", ["mailto:someone@example.com", "http://example.com/x.md", "#top"])
def test_mail_web_and_own_heading_links_pass(tmp_path, link):
    proc = run(repo(tmp_path, {"README.md": f"# Top\n\n[x]({link})\n"}))
    assert proc.returncode == 0, proc.stdout


def test_links_in_inline_code_and_tilde_fences_are_ignored(tmp_path):
    text = "Write `[x](nowhere.md)` like this.\n\n~~~\n[y](nowhere.md)\n~~~\n"
    proc = run(repo(tmp_path, {"README.md": text}))
    assert proc.returncode == 0, proc.stdout


def test_links_resolve_from_the_linking_file_s_folder(tmp_path):
    proc = run(repo(tmp_path, {"docs/a.md": "[b](b.md) [up](../README.md) [img](img/d.svg)\n",
                               "docs/b.md": "x\n", "README.md": "x\n", "docs/img/d.svg": "<svg/>\n"}))
    assert proc.returncode == 0, proc.stdout


@pytest.mark.parametrize(("heading", "anchor"), [
    ("## What is not proven", "what-is-not-proven"),
    ("## The `airlock` command, and why", "the-airlock-command-and-why"),
    ("### Status and terms", "status-and-terms"),
    ("## How it is built, and why", "how-it-is-built-and-why"),
    ("## Step 2: a [link](README.md) in it", "step-2-a-link-in-it"),
])
def test_anchors_follow_github_s_heading_rule(tmp_path, heading, anchor):
    proc = run(repo(tmp_path, {"README.md": f"{heading}\n\n[here](#{anchor})\n"}))
    assert proc.returncode == 0, proc.stdout


def test_a_repeated_heading_gets_a_number(tmp_path):
    text = "## Notes\n\n## Notes\n\n[second](#notes-1) [third](#notes-2)\n"
    proc = run(repo(tmp_path, {"README.md": text}))
    assert proc.stdout.splitlines() == ["README.md:5: no heading #notes-2 in README.md"]


def test_untracked_pages_are_not_checked(tmp_path):
    root = repo(tmp_path, {"README.md": "x\n"})
    (root / "draft.md").write_text("[x](nowhere.md)\n")
    assert run(root).returncode == 0



def test_a_link_out_of_the_repository_is_one_line_and_no_traceback(tmp_path):
    proc = run(repo(tmp_path, {"README.md": "[x](../outside.md)\n"}))
    assert proc.returncode == 1
    assert proc.stdout.splitlines() == ["README.md:1: ../outside.md leaves the repository"]
    assert proc.stderr == ""


def test_image_sources_in_html_are_checked_like_links(tmp_path):
    page = ('<picture>\n'
            '  <source media="(prefers-color-scheme: dark)" srcset="img/a-dark.svg">\n'
            '  <img alt="A" src="img/a-light.svg" width="760">\n'
            '</picture>\n'
            '<img alt="B" src="img/missing.svg">\n'
            '<source srcset="img/a-dark.svg 2x, img/gone.svg 1x">\n'
            '<img src="https://example.com/x.svg">\n')
    proc = run(repo(tmp_path, {"docs/page.md": page, "docs/img/a-dark.svg": "<svg/>\n",
                               "docs/img/a-light.svg": "<svg/>\n"}))
    assert proc.returncode == 1
    assert proc.stdout.splitlines() == ["docs/page.md:5: no file docs/img/missing.svg",
                                        "docs/page.md:6: no file docs/img/gone.svg"]
