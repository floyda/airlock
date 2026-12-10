import json
import re
import subprocess

import pytest

from airlock_harness import scorecard
from airlock_sandbox import image, paths

DOCKERFILE = (paths.HERE / "Dockerfile").read_text()
PINNED_BASE = "nvcr.io/nvidia/base/ubuntu:24.04@sha256:8b39ffabffe34dbd03644f0d92e82587681bca5ced1cf762a9c9d6523e177b17"
PINNED_UV = "ghcr.io/astral-sh/uv:0.12.13@sha256:b485bd65cc2cf1c9a93b3554012c9c3778cf7b1b5fd3d3096ce9e1226c97e1e6"


def test_the_sandbox_package_and_the_harness_agree_on_the_harness_hash():
    assert image.harness_hash() == scorecard.source_hash()


def test_the_base_image_is_named_by_digest_and_every_tool_by_an_exact_version():
    assert re.search(r"^ARG BASE=nvcr\.io/nvidia/base/ubuntu:24\.04@sha256:[0-9a-f]{64}$", DOCKERFILE, re.M)
    assert re.search(r"^ARG UV_IMAGE=ghcr\.io/astral-sh/uv:0\.12\.13@sha256:[0-9a-f]{64}$", DOCKERFILE, re.M)
    assert "uv python install 3.14.7" in DOCKERFILE and "claude-code@2.1.314" in DOCKERFILE
    assert "node-v22.11.0-linux-$node_arch.tar.xz" in DOCKERFILE and "linux-arm64" not in DOCKERFILE
    assert re.search(r"arm64\) node_arch=arm64", DOCKERFILE) and re.search(r"amd64\) node_arch=x64", DOCKERFILE)
    assert f"LABEL {image.LABEL}=$HARNESS_HASH" in DOCKERFILE


def docker(answer: dict | None, code: int = 0, said: bytes = b""):
    def run(argv, **kwargs):
        assert argv[:3] == ["docker", "image", "inspect"]
        return subprocess.CompletedProcess(argv, code, json.dumps([answer] if answer else []).encode(), said)
    return run


def test_inspect_gives_the_images_id_and_label_and_nones_when_there_is_no_image(monkeypatch):
    monkeypatch.setattr(image.subprocess, "run", docker({"Id": "sha256:abc", "Config": {"Labels": {image.LABEL: "sha256:old"}}}))
    assert image.inspect("airlock-base:dev") == {"name": "airlock-base:dev", "id": "sha256:abc", "harness_hash": "sha256:old"}
    monkeypatch.setattr(image.subprocess, "run", docker({"Id": "sha256:abc", "Config": {"Labels": None}}))
    assert image.inspect("x")["harness_hash"] is None
    monkeypatch.setattr(image.subprocess, "run", docker(None, code=1))
    assert image.inspect("x") == {"name": "x", "id": None, "harness_hash": None}

    def no_docker(argv, **kwargs):
        raise FileNotFoundError("docker")

    monkeypatch.setattr(image.subprocess, "run", no_docker)
    assert image.inspect("x") == {"name": "x", "id": None, "harness_hash": None}


@pytest.mark.parametrize("label, said", [("same", None), ("sha256:old", "older harness"), (None, "no harness label")])
def test_an_image_is_stale_when_its_label_is_not_this_checkouts_harness(monkeypatch, label, said):
    label = image.harness_hash() if label == "same" else label
    monkeypatch.setattr(image.subprocess, "run", docker({"Id": "sha256:abc", "Config": {"Labels": {image.LABEL: label} if label else {}}}))
    found = image.stale("airlock-base:dev")
    assert (found is None) if said is None else (said in found and "airlock-sandbox build-image" in found)


def test_an_image_that_is_not_built_is_stale_too(monkeypatch):
    monkeypatch.setattr(image.subprocess, "run", docker(None, code=1, said=b"Error response from daemon: No such image: x\n"))
    assert "is not on this machine" in image.stale("airlock-base:dev")


def test_a_docker_that_cannot_be_asked_is_not_called_an_unbuilt_image(monkeypatch):
    monkeypatch.setattr(image.subprocess, "run", docker(None, code=1, said=b"Cannot connect to the Docker daemon at unix:///x"))
    found = image.stale("airlock-base:dev")
    assert "cannot ask Docker" in found and "is not on this machine" not in found

    def no_docker(argv, **kwargs):
        raise FileNotFoundError("docker")

    monkeypatch.setattr(image.subprocess, "run", no_docker)
    assert "cannot ask Docker" in image.stale("airlock-base:dev")


def test_build_passes_the_harness_hash_as_a_build_argument(monkeypatch):
    seen: list[list[str]] = []
    monkeypatch.setattr(image.subprocess, "run", lambda argv, **kwargs: seen.append(argv) or subprocess.CompletedProcess(argv, 0))
    assert image.build("airlock-base:t") == "airlock-base:t"
    (argv,) = seen
    assert argv[:2] == ["docker", "build"] and argv[argv.index("-t") + 1] == "airlock-base:t"
    assert argv[argv.index("--build-arg") + 1] == f"HARNESS_HASH={image.harness_hash()}"


@pytest.mark.parametrize("name", [
    "airlock-base:dev", "registry.example.com/owner/airlock-base:1", "registry.example.com:5000/a/b:v1.2_x",
    "airlock-base:dev@sha256:" + "0" * 64,
])
def test_an_image_name_with_a_tag_and_an_optional_digest_is_taken(name):
    assert paths.image_name_problem(name) is None


@pytest.mark.parametrize("name", [
    "airlock-base", "Airlock:dev", "-airlock:dev", "airlock:-dev", "airlock:dev@sha256:abc", "airlock:dev@md5:" + "0" * 32,
    "air lock:dev", "airlock:dev;rm", "", "registry.example.com:5000/airlock",
])
def test_anything_that_is_not_an_image_name_is_refused(name):
    assert "is not an image name" in paths.image_name_problem(name)


def test_the_base_image_is_the_one_given_then_airlock_image_then_the_default(monkeypatch):
    monkeypatch.delenv("AIRLOCK_IMAGE", raising=False)
    assert paths.base() == "airlock-base:dev"
    monkeypatch.setenv("AIRLOCK_IMAGE", "from-env:1")
    assert paths.base() == "from-env:1"
    assert paths.base("registry.example.com/owner/airlock-base:2") == "registry.example.com/owner/airlock-base:2"


def test_a_base_image_given_once_is_not_kept_for_the_next_ask(monkeypatch):
    monkeypatch.delenv("AIRLOCK_IMAGE", raising=False)
    paths.base("registry.example.com/owner/airlock-base:2")
    assert paths.base() == "airlock-base:dev"


@pytest.mark.parametrize("label, answer", [(None, None), ("sha256:old", None), ("same", None)])
def test_the_stale_messages_name_the_configured_image_and_say_how_to_build_or_pull_it(monkeypatch, label, answer):
    label = image.harness_hash() + "x" if label == "same" else label
    asked: list[str] = []

    def run(argv, **kwargs):
        asked.append(argv[-1])
        return subprocess.CompletedProcess(argv, 0, json.dumps([{"Id": "sha256:abc", "Config": {"Labels": {image.LABEL: label} if label else {}}}]).encode(), b"")

    monkeypatch.setattr(image.subprocess, "run", run)
    found = image.stale("registry.example.com/owner/airlock-base:2")
    assert asked == ["registry.example.com/owner/airlock-base:2"]
    assert "the sandbox image registry.example.com/owner/airlock-base:2 " in found
    assert "`airlock-sandbox build-image --name registry.example.com/owner/airlock-base:2`" in found
    assert "`airlock-sandbox check-image registry.example.com/owner/airlock-base:2`" in found and "pull" in found
    assert "build-image`" not in found


def test_an_image_that_is_not_here_names_itself_and_the_command_with_its_name(monkeypatch):
    monkeypatch.setattr(image.subprocess, "run", docker(None, code=1, said=b"Error: No such image: x\n"))
    found = image.stale("registry.example.com/owner/airlock-base:2")
    assert found.startswith("the sandbox image registry.example.com/owner/airlock-base:2 is not on this machine")
    assert "build-image --name registry.example.com/owner/airlock-base:2" in found


def test_inspect_with_no_name_asks_about_the_configured_base_image(monkeypatch):
    monkeypatch.setenv("AIRLOCK_IMAGE", "registry.example.com/owner/airlock-base:2")
    monkeypatch.setattr(image.subprocess, "run", docker(None, code=1, said=b"No such image"))
    assert image.inspect()["name"] == "registry.example.com/owner/airlock-base:2"


def test_build_names_the_image_it_is_given_and_passes_each_build_argument_unchanged(monkeypatch):
    seen: list[list[str]] = []
    monkeypatch.setattr(image.subprocess, "run", lambda argv, **kwargs: seen.append(argv) or subprocess.CompletedProcess(argv, 0))
    assert image.build("mine/airlock-base:3", ["BASE=example.invalid/ubuntu:24.04", "EMPTY=", "SPACED=a b=c"]) == "mine/airlock-base:3"
    (argv,) = seen
    assert argv[argv.index("-t") + 1] == "mine/airlock-base:3"
    given = [argv[i + 1] for i, word in enumerate(argv) if word == "--build-arg"]
    assert given == [f"HARNESS_HASH={image.harness_hash()}", "BASE=example.invalid/ubuntu:24.04", "EMPTY=", "SPACED=a b=c"]
    assert argv[-1] == str(paths.HERE.parent)


def test_build_with_no_name_builds_the_configured_base_image(monkeypatch):
    seen: list[list[str]] = []
    monkeypatch.setattr(image.subprocess, "run", lambda argv, **kwargs: seen.append(argv) or subprocess.CompletedProcess(argv, 0))
    monkeypatch.setenv("AIRLOCK_IMAGE", "registry.example.com/owner/airlock-base:2")
    assert image.build() == "registry.example.com/owner/airlock-base:2"
    assert seen[0][seen[0].index("-t") + 1] == "registry.example.com/owner/airlock-base:2"


@pytest.mark.parametrize("name, args, says", [
    ("not a name", [], "not an image name"),
    ("mine:1", ["NOEQUALS"], "KEY=VALUE"),
    ("mine:1", ["=x"], "KEY=VALUE"),
    ("mine:1", ["HARNESS_HASH=sha256:forged"], "set by build-image itself"),
])
def test_build_refuses_a_bad_name_a_bad_build_argument_and_the_harness_hash_before_docker_runs(monkeypatch, name, args, says):
    monkeypatch.setattr(image.subprocess, "run", lambda argv, **kwargs: pytest.fail("docker was run"))
    with pytest.raises(ValueError, match=says):
        image.build(name, args)


def check_docker(label: str | None, inside: str | None, *, found: bool = True):
    """A fake docker for `check`: inspect answers with the label, and running the harness inside prints `inside`."""
    seen: list[list[str]] = []

    def run(argv, **kwargs):
        seen.append(argv)
        if argv[:3] == ["docker", "image", "inspect"]:
            if not found:
                return subprocess.CompletedProcess(argv, 1, b"[]", b"Error: No such image: x\n")
            labels = {image.LABEL: label} if label else {}
            return subprocess.CompletedProcess(argv, 0, json.dumps([{"Id": "sha256:abc", "Config": {"Labels": labels}}]).encode(), b"")
        if argv[:2] == ["docker", "run"]:
            return subprocess.CompletedProcess(argv, 0 if inside else 1, (inside or "").encode() + b"\n", b"")
        pytest.fail(f"unexpected docker call {argv}")
    return run, seen


def test_check_image_passes_an_image_whose_label_and_harness_inside_are_both_this_checkouts(monkeypatch):
    ours = image.harness_hash()
    run, seen = check_docker(ours, ours)
    monkeypatch.setattr(image.subprocess, "run", run)
    assert image.check("registry.example.com/owner/airlock-base:2") is None
    (ran,) = [argv for argv in seen if argv[:2] == ["docker", "run"]]
    assert ran[ran.index("--network") + 1] == "none" and "sha256:abc" in ran and image.HARNESS_PYTHON in ran
    assert not any("pull" in argv for argv in seen)


@pytest.mark.parametrize("label, inside, says", [
    (None, "same", "has no harness label"),
    ("sha256:other", "same", "labelled with another harness"),
    ("same", "sha256:other", "although its label says it is"),
    ("same", None, "could not be run"),
])
def test_check_image_finds_a_wrong_label_or_a_harness_inside_that_differs_from_its_label(monkeypatch, label, inside, says):
    ours = image.harness_hash()
    run, _ = check_docker(ours if label == "same" else label, ours if inside == "same" else inside)
    monkeypatch.setattr(image.subprocess, "run", run)
    assert says in image.check("mine:1")


def test_check_image_never_pulls_an_image_that_is_not_here(monkeypatch):
    run, seen = check_docker(None, None, found=False)
    monkeypatch.setattr(image.subprocess, "run", run)
    assert "is not on this machine; airlock never pulls one" in image.check("registry.example.com/owner/airlock-base:2")
    assert all(argv[:3] == ["docker", "image", "inspect"] for argv in seen)


def test_check_image_refuses_what_is_not_an_image_name_without_asking_docker(monkeypatch):
    monkeypatch.setattr(image.subprocess, "run", lambda argv, **kwargs: pytest.fail("docker was run"))
    assert "not an image name" in image.check("--help")


def instructions(text: str) -> list[str]:
    """Each instruction of a Dockerfile on one line, comments gone and continued lines joined."""
    joined = re.sub(r"\\\n", " ", "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#")))
    return [line.strip() for line in joined.splitlines() if line.strip()]


def test_a_build_with_no_arguments_starts_from_the_same_pinned_base_and_uv_as_before():
    listed = instructions(DOCKERFILE)
    assert listed[:4] == [f"ARG BASE={PINNED_BASE}", f"ARG UV_IMAGE={PINNED_UV}", "FROM ${UV_IMAGE} AS uv", "FROM ${BASE}"]
    assert [line for line in listed if line.startswith("FROM")] == ["FROM ${UV_IMAGE} AS uv", "FROM ${BASE}"]
    assert "COPY --from=uv /uv /usr/local/bin/uv" in listed


TRUST = ("RUN --mount=type=bind,source=images/extra-ca,target=/tmp/extra-ca "
         "--mount=type=bind,source=images/extra-ca.sh,target=/tmp/airlock-extra-ca.sh sh /tmp/airlock-extra-ca.sh /tmp/extra-ca")
CERT = "-----BEGIN CERTIFICATE-----\n{}\n-----END CERTIFICATE-----\n"


def test_extra_certificates_are_trusted_after_ca_certificates_is_installed_and_before_anything_is_downloaded():
    listed = instructions(DOCKERFILE)
    apt = next(i for i, line in enumerate(listed) if "apt-get install" in line and "ca-certificates" in line)
    trust = listed.index(TRUST)
    assert apt < trust
    # The folder and the script are mounted for the one step, never copied: no layer holds them.
    assert not any("extra-ca" in line for line in listed if not line.startswith("RUN --mount=")), "copied, not mounted"
    # Nothing can fetch before the trust step: its only RUN is the one that installs ca-certificates, and there is no ADD.
    assert [line for line in listed[:trust] if line.startswith("RUN ")] == [listed[apt]]
    assert not any(line.startswith("ADD ") for line in listed[:trust])
    downloads = [i for i, line in enumerate(listed) if "uv python install" in line or "curl -" in line or "npm install" in line]
    assert downloads and trust < min(downloads) and trust < listed.index("COPY --from=uv /uv /usr/local/bin/uv")
    assert listed[trust + 1:trust + 3] == ["ARG SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt",
                                           "ARG NODE_EXTRA_CA_CERTS=/etc/ssl/certs/ca-certificates.crt"]
    # Set once: a later line could not change what the downloads trust.
    for name in ("SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS"):
        assert sum(1 for line in listed if re.match(rf"(ARG|ENV) .*\b{name}\b", line)) == 1, name


def test_the_trust_settings_are_for_the_build_s_steps_and_never_in_the_image_s_environment():
    env = [line for line in instructions(DOCKERFILE) if line.startswith("ENV ")]
    assert env and not any(word in line for line in env for word in ("SSL_CERT", "CA_CERTS", "CA_BUNDLE"))


def test_no_certificate_in_the_extra_ca_folder_can_be_committed_and_the_folder_reaches_the_build():
    root = paths.HERE.parent
    ignored = subprocess.run(["git", "-C", str(root), "check-ignore", "-q", "images/extra-ca/corporate.crt"])
    kept = subprocess.run(["git", "-C", str(root), "check-ignore", "-q", "images/extra-ca/.gitkeep"])
    assert ignored.returncode == 0 and kept.returncode == 1
    dockerignore = (root / ".dockerignore").read_text().splitlines()
    # Of images/, the build is given the folder and the script and nothing else.
    assert [line for line in dockerignore if line.startswith("!")] == ["!harness", "!images/extra-ca", "!images/extra-ca.sh"]
    assert [line for line in dockerignore if "images" in line] == ["!images/extra-ca", "!images/extra-ca.sh"]


@pytest.fixture
def extra_ca(tmp_path):
    """The extra-certificate step, writing into a store under tmp_path, with a fake update-ca-certificates. Called
    with a folder, it returns the finished process; the store and whether the fake ran are beside it."""
    store = tmp_path / "store"
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "update-ca-certificates").write_text(f"#!/bin/sh\necho ran > {tmp_path}/updated\n")
    (fake_bin / "update-ca-certificates").chmod(0o755)
    runnable = tmp_path / "extra-ca.sh"
    runnable.write_text((paths.HERE / "extra-ca.sh").read_text().replace("/usr/local/share/ca-certificates/airlock-extra", str(store)))

    def run(folder):
        return subprocess.run(["sh", str(runnable), str(folder)], env={"PATH": f"{fake_bin}:/usr/bin:/bin"},
                              capture_output=True, text=True)

    run.store, run.updated = store, tmp_path / "updated"
    return run


def folder_of(where, files: dict[str, str]):
    where.mkdir()
    for name, text in files.items():
        (where / name).write_text(text)
    return where


def test_the_extra_certificate_step_adds_nothing_when_the_folder_holds_only_gitkeep(tmp_path, extra_ca):
    empty = folder_of(tmp_path / "empty", {".gitkeep": ""})
    done = extra_ca(empty)
    assert done.returncode == 0 and done.stdout == "" and done.stderr == ""
    assert not extra_ca.store.exists() and not extra_ca.updated.exists() and (empty / ".gitkeep").exists()


def test_the_extra_certificate_step_keeps_every_crt_and_pem_file_under_its_own_name_and_counts_them(tmp_path, extra_ca):
    given = folder_of(tmp_path / "given", {"one.crt": CERT.format("ONE"), "one.pem": CERT.format("PEM"),
                                           "two.pem": CERT.format("TWO")})
    done = extra_ca(given)
    assert done.returncode == 0, done.stderr
    assert sorted(p.name for p in extra_ca.store.iterdir()) == ["one.crt", "one.pem.crt", "two.pem.crt"]
    assert (extra_ca.store / "one.pem.crt").read_text() == CERT.format("PEM")
    assert "trusted 3 extra certificate file(s)" in done.stdout
    # The folder is a read-only mount in the build: the step reads it and leaves it alone.
    assert extra_ca.updated.exists() and sorted(p.name for p in given.iterdir()) == ["one.crt", "one.pem", "two.pem"]


def test_the_extra_certificate_step_names_each_file_it_does_not_take_and_goes_on(tmp_path, extra_ca):
    given = folder_of(tmp_path / "given", {".gitkeep": "", "corp.cer": CERT.format("CER"), "CORP.CRT": CERT.format("UP"),
                                           "binary.crt": "\x30\x82 not PEM", "kept.crt": CERT.format("KEPT")})
    done = extra_ca(given)
    assert done.returncode == 0, done.stderr
    assert sorted(p.name for p in extra_ca.store.iterdir()) == ["kept.crt"]
    assert "trusted 1 extra certificate file(s)" in done.stdout
    refused = [line for line in done.stderr.splitlines() if "not taken" in line]
    assert len(refused) == 3 and ".gitkeep" not in done.stderr
    for name in ("corp.cer", "CORP.CRT", "binary.crt"):
        (line,) = [line for line in refused if line.startswith(name + ":")]
        assert "*.crt" in line and "*.pem" in line and "PEM" in line


def test_the_extra_certificate_step_refuses_a_private_key_before_anything_reaches_the_store(tmp_path, extra_ca):
    # Not a key: the words a key file starts with, put together here so that no scanner takes this line for one.
    words = "PRIVATE " + "KEY"
    key = f"-----BEGIN {words}-----\nnot a key\n-----END {words}-----\n"
    given = folder_of(tmp_path / "given", {"a.crt": CERT.format("A"), "z.pem": CERT.format("Z") + key})
    done = extra_ca(given)
    assert done.returncode != 0 and not extra_ca.store.exists() and not extra_ca.updated.exists()
    (line,) = done.stderr.strip().splitlines()
    assert line.startswith("z.pem:") and "private key" in line and "certificate authority's certificate" in line
    assert "SECRET" not in done.stdout + done.stderr
