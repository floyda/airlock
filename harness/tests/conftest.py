"""A tiny project for the harness's own tests: `greet` asks the `names` twin for a name."""
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from airlock_harness import loader
from airlock_harness.models import Scenario

MANIFEST = {
    "project": "tiny",
    "criteria": ["AC-01", "AC-02"],
    "entry_points": {name: f"bin/{name}" for name in ("greet", "show", "slow", "fork", "flood")},
    "twins": {"names": "twins/names"},
}


def _write_exec(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text))
    path.chmod(0o755)
    return path


def scenario_doc(sid: str = "s1", **over) -> dict:
    doc = {
        "id": sid,
        "criteria": ["AC-01"],
        "steps": [{
            "run": "greet",
            "args": ["anyone"],
            "env": {"NAMES_CMD": "{twin:names}"},
            "expect": {"exit": 0, "stdout": {"json": {"hello": "World"}}},
        }],
    }
    return doc | over


@pytest.fixture
def write_exec():
    return _write_exec


@pytest.fixture
def project(tmp_path):
    hold, build = tmp_path / "holdouts", tmp_path / "build"
    (hold / "scenarios").mkdir(parents=True)
    (hold / "fixtures").mkdir()
    (hold / "fixtures" / "in.txt").write_text("fixture text\n")
    _write_exec(hold / "twins" / "names", """\
        #!/bin/sh
        [ "$1" = "crash" ] && exit 70
        [ "$1" = "nobody" ] && exit 1
        [ "$1" = "hang" ] && sleep 30
        echo "${TWIN_NAME:-World}"
        """)
    _write_exec(build / "bin" / "greet", """\
        #!/bin/sh
        name=$("$NAMES_CMD" "$1") || { echo '{"error": "NO_NAME"}'; exit 1; }
        printf '{"hello": "%s"}\\n' "$name"
        """)
    _write_exec(build / "bin" / "show", '#!/bin/sh\ncat "$1"\n')
    _write_exec(build / "bin" / "slow", "#!/bin/sh\nsleep 30\n")
    _write_exec(build / "bin" / "fork", "#!/bin/sh\n(while true; do echo . >> beat; sleep 0.05; done) &\necho done\n")
    _write_exec(build / "bin" / "flood", "#!/bin/sh\nwhile true; do echo 0123456789; done\n")

    def manifest(**over):
        (hold / "airlock.yaml").write_text(yaml.safe_dump(MANIFEST | over))

    def add(sid="s1", filename=None, **over):
        path = hold / "scenarios" / f"{filename or sid}.yaml"
        path.write_text(yaml.safe_dump(scenario_doc(sid, **over)))

    manifest()
    return SimpleNamespace(
        holdouts=hold, build=build, manifest=manifest, add=add, doc=scenario_doc,
        scenario=lambda **over: Scenario.model_validate(scenario_doc(**over)),
        load=lambda: loader.load(hold),
    )
