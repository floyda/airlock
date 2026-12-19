"""A lane's own image: the shape its definition must have, how it is named, and that a changed harness is refused."""
import subprocess

import pytest

from airlock_sandbox import image, layers

GOOD = "ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\nRUN echo tool > /usr/local/bin/tool\n"
INSPECT = "[{{json .RepoTags}},{{json .RepoDigests}}]"   # what _discard asks of an image before removing it
BASE = {"name": "airlock-base:dev", "id": "sha256:aaaa", "harness_hash": "sha256:cafe"}


@pytest.fixture(autouse=True)
def a_known_base_image(monkeypatch):
    monkeypatch.setattr(image, "inspect", lambda name=None: dict(BASE))
    monkeypatch.setattr(image, "harness_hash", lambda package=None: "sha256:cafe")
    monkeypatch.setattr(image, "stale", lambda name=None: None)


def test_a_definition_that_starts_from_the_airlock_base_has_nothing_wrong():
    assert layers.problems(GOOD) == []
    assert layers.problems("# a comment\n\nARG AIRLOCK_BASE\nFROM $AIRLOCK_BASE\nRUN a \\\n  && b\n") == []


@pytest.mark.parametrize("text, says", [
    ("", "must begin with `ARG AIRLOCK_BASE`"),
    ("FROM ubuntu:24.04\n", "must begin with `ARG AIRLOCK_BASE`"),
    ("ARG AIRLOCK_BASE=ubuntu\nFROM ${AIRLOCK_BASE}\n", "must begin with `ARG AIRLOCK_BASE`"),
    ("ARG AIRLOCK_BASE\nRUN true\nFROM ${AIRLOCK_BASE}\n", "second instruction must be `FROM ${AIRLOCK_BASE}`"),
    ("ARG AIRLOCK_BASE\nFROM ubuntu:24.04\n", "second instruction must be `FROM ${AIRLOCK_BASE}`"),
    ("ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE} AS one\n", "second instruction must be `FROM ${AIRLOCK_BASE}`"),
    (GOOD + "FROM ubuntu:24.04\n", "only one FROM"),
    (GOOD + "COPY tool /usr/local/bin/tool\n", "COPY has no files to copy"),
    (GOOD + "ADD https://example.invalid/x /x\n", "ADD has no files to copy"),
    (GOOD + "FROM\tubuntu:24.04\n", "only one FROM"),
    (GOOD + "COPY\tfile /x\n", "COPY has no files to copy"),
    ("\ufeff" + GOOD, "starts with a byte order mark; save it without one"),
    ("# escape=`\n" + GOOD, "parser directives are not allowed"),
    ("# syntax=example.invalid/frontend:1\n" + GOOD, "parser directives are not allowed"),
])
def test_a_definition_of_another_shape_is_refused_saying_why(text, says):
    assert any(says in each for each in layers.problems(text)), layers.problems(text)


def test_a_line_ending_in_two_backslashes_ends_there_so_a_second_from_after_it_is_seen():
    assert any("only one FROM" in each for each in layers.problems(GOOD + "RUN echo hi \\\\\nFROM other:latest\n"))


def test_a_line_ending_in_three_backslashes_ends_there_so_a_second_from_after_it_is_seen():
    assert any("only one FROM" in each for each in layers.problems(GOOD + "RUN echo hi \\\\\\\nFROM other:latest\n"))


def test_a_line_ending_in_one_backslash_still_continues_onto_the_next():
    assert layers.problems(GOOD + "RUN echo hi \\\n  FROM other:latest\n") == []


@pytest.mark.parametrize("line", ["RUN <<EOF\necho hi\nEOF\n", "COPY <<-END /x\nhi\nEND\n"])
def test_a_definition_holding_a_here_document_is_refused(line):
    assert layers.problems(GOOD + line) == [
        "here-documents are not understood by this check: write the lines out"]


def test_tabs_between_words_and_comments_after_the_first_instruction_are_fine():
    assert layers.problems("ARG\tAIRLOCK_BASE\nFROM\t${AIRLOCK_BASE}\n") == []
    assert layers.problems(GOOD + "# note=fine\n") == []


def test_copying_from_another_image_is_allowed():
    assert layers.problems(GOOD + "COPY --from=tools.example/tool:1 /tool /usr/local/bin/tool\n") == []


def test_the_tag_follows_the_definition_the_base_image_and_the_harness(monkeypatch):
    first = layers.tag(GOOD)
    assert first.startswith("airlock-layer:") and len(first) == len("airlock-layer:") + 20
    assert layers.tag(GOOD) == first and layers.tag(GOOD + "RUN true\n") != first
    monkeypatch.setattr(image, "inspect", lambda name=None: dict(BASE, id="sha256:bbbb"))
    rebased = layers.tag(GOOD)
    assert rebased != first
    monkeypatch.setattr(image, "harness_hash", lambda package=None: "sha256:beef")
    assert layers.tag(GOOD) not in (first, rebased)


def docker(script: list[tuple[int, bytes]]):
    """A stand-in for subprocess.run: answers each docker call in turn, and keeps the calls. A step that is an
    exception is raised. A build writes the image id to the file named after --iidfile."""
    calls: list[tuple[list[str], dict]] = []

    def run(argv, **kwargs):
        calls.append((list(argv), kwargs))
        step = script[len(calls) - 1] if len(calls) <= len(script) else (0, b"")
        if isinstance(step, BaseException):
            raise step
        if "--iidfile" in argv:
            with open(argv[argv.index("--iidfile") + 1], "w") as written:
                written.write("sha256:built")
        return subprocess.CompletedProcess(argv, step[0], step[1], b"")

    return run, calls


def test_a_build_feeds_the_definition_on_standard_input_with_no_context_and_names_the_image_once_its_harness_is_checked(monkeypatch):
    run, calls = docker([(0, b""), (0, b"sha256:cafe\n"), (0, b"")])
    monkeypatch.setattr(layers.subprocess, "run", run)
    name = layers.build(GOOD)
    assert name == layers.tag(GOOD)
    (build, given), (inside, _), (tagged, _) = calls
    assert build[:3] == ["docker", "build", "--iidfile"] and "-t" not in build
    assert build[4:] == ["--build-arg", "AIRLOCK_BASE=airlock-base:dev", "-"]
    assert given["input"] == GOOD.encode()
    assert inside[:6] == ["docker", "run", "--rm", "--network", "none", "--entrypoint"] and "sha256:built" in inside
    assert tagged == ["docker", "tag", "sha256:built", name]


def removed(calls):
    return [argv for argv, _ in calls if argv[:3] == ["docker", "image", "rm"]]


def test_a_failed_check_on_an_image_with_no_name_inspects_it_then_removes_it_without_force(monkeypatch):
    run, calls = docker([(0, b""), (0, b"sha256:0000\n"), (0, b"[[],[]]"), (0, b"")])
    monkeypatch.setattr(layers.subprocess, "run", run)
    with pytest.raises(layers.LayerError, match="the harness package inside the built image"):
        layers.build(GOOD)
    assert calls[2][0] == ["docker", "image", "inspect", "--format", INSPECT, "sha256:built"]
    assert removed(calls) == [["docker", "image", "rm", "sha256:built"]]
    assert not any(argv[:2] == ["docker", "tag"] for argv, _ in calls)


@pytest.mark.parametrize("answer", [(0, b'[["airlock-base:dev"],[]]'), (0, b'[["airlock-layer:earlier"],[]]'),
                                    (1, b""), (0, b"not json"), (0, b'["airlock-base:dev"]')])
def test_a_failed_check_removes_nothing_when_the_image_has_a_name_or_cannot_be_asked_about(monkeypatch, answer):
    run, calls = docker([(0, b""), (0, b"sha256:0000\n"), answer])
    monkeypatch.setattr(layers.subprocess, "run", run)
    with pytest.raises(layers.LayerError, match="the harness package inside the built image"):
        layers.build(GOOD)
    assert removed(calls) == []


def test_an_interrupted_check_on_an_image_with_a_name_removes_nothing_and_never_names_it(monkeypatch):
    run, calls = docker([(0, b""), KeyboardInterrupt(), (0, b'[["airlock-base:dev"],[]]')])
    monkeypatch.setattr(layers.subprocess, "run", run)
    with pytest.raises(KeyboardInterrupt):
        layers.build(GOOD)
    assert removed(calls) == []
    assert not any(argv[:2] == ["docker", "tag"] for argv, _ in calls)


def test_an_interrupted_check_on_an_image_with_no_name_removes_it(monkeypatch):
    run, calls = docker([(0, b""), KeyboardInterrupt(), (0, b"[null,null]"), (0, b"")])
    monkeypatch.setattr(layers.subprocess, "run", run)
    with pytest.raises(KeyboardInterrupt):
        layers.build(GOOD)
    assert removed(calls) == [["docker", "image", "rm", "sha256:built"]]


def test_a_tag_that_docker_refuses_removes_the_unnamed_image_and_is_refused(monkeypatch):
    run, calls = docker([(0, b""), (0, b"sha256:cafe\n"), (1, b""), (0, b"[[],[]]"), (0, b"")])
    monkeypatch.setattr(layers.subprocess, "run", run)
    with pytest.raises(layers.LayerError, match="docker tag"):
        layers.build(GOOD)
    assert removed(calls) == [["docker", "image", "rm", "sha256:built"]]


def test_a_failed_build_never_removes_a_good_image_of_the_same_name(monkeypatch):
    run, calls = docker([(1, b"")])
    monkeypatch.setattr(layers.subprocess, "run", run)
    with pytest.raises(layers.LayerError, match="exit status 1"):
        layers.build(GOOD)
    assert not any(argv[:3] == ["docker", "image", "rm"] for argv, _ in calls)


def test_a_bad_definition_and_a_stale_base_are_each_refused_before_docker_is_run(monkeypatch):
    run, calls = docker([])
    monkeypatch.setattr(layers.subprocess, "run", run)
    with pytest.raises(layers.LayerError, match="AIRLOCK_BASE"):
        layers.build("FROM ubuntu\n")
    monkeypatch.setattr(image, "stale", lambda name=None: "the sandbox image airlock-base:dev is not built")
    with pytest.raises(layers.LayerError, match="not built"):
        layers.build(GOOD)
    assert calls == []


def test_a_layer_has_no_name_when_the_base_image_cannot_be_asked_about(monkeypatch):
    monkeypatch.setattr(image, "inspect", lambda name=None: dict(BASE, id=None))
    with pytest.raises(layers.LayerError, match="base image cannot be asked about"):
        layers.tag(GOOD)


def test_an_image_is_missing_until_it_is_built_on_this_checkout_s_harness(monkeypatch):
    answers = {"id": None, "harness_hash": None}
    monkeypatch.setattr(image, "_ask", lambda name: (dict(answers, name=name), True))
    assert layers.missing("airlock-layer:abc") == "the image airlock-layer:abc is not built"
    answers.update(id="sha256:1")
    assert layers.missing("airlock-layer:abc") == "the image airlock-layer:abc has no harness label"
    answers.update(harness_hash="sha256:old")
    assert "older harness" in layers.missing("airlock-layer:abc")
    answers.update(harness_hash="sha256:cafe")
    assert layers.missing("airlock-layer:abc") is None
    monkeypatch.setattr(image, "_ask", lambda name: ({"name": name, "id": None, "harness_hash": None}, False))
    assert "cannot ask Docker" in layers.missing("airlock-layer:abc")


def test_a_layer_is_built_on_the_configured_base_image(monkeypatch):
    run, calls = docker([(0, b""), (0, b"sha256:cafe\n"), (0, b"")])
    monkeypatch.setattr(layers.subprocess, "run", run)
    layers.build(GOOD, "registry.example.com/owner/airlock-base:2")
    build = calls[0][0]
    assert build[4:] == ["--build-arg", "AIRLOCK_BASE=registry.example.com/owner/airlock-base:2", "-"]


def test_a_build_checks_and_names_the_layer_by_the_base_it_was_given(monkeypatch):
    monkeypatch.delenv("AIRLOCK_IMAGE", raising=False)
    asked: list = []
    monkeypatch.setattr(image, "stale", lambda name=None: asked.append(("stale", name)))
    monkeypatch.setattr(image, "inspect", lambda name=None: asked.append(("inspect", name)) or dict(BASE))
    run, _ = docker([(0, b""), (0, b"sha256:cafe\n"), (0, b"")])
    monkeypatch.setattr(layers.subprocess, "run", run)
    layers.build(GOOD, "registry.example.com/owner/airlock-base:2")
    assert asked == [("stale", "registry.example.com/owner/airlock-base:2"),
                     ("inspect", "registry.example.com/owner/airlock-base:2")]


def test_a_failed_check_removes_nothing_when_the_image_has_no_tag_but_was_pulled_by_digest(monkeypatch):
    # What Docker 29 answers for an image pulled as name:tag@sha256:<digest>: no tags, one digest.
    run, calls = docker([(0, b""), (0, b"sha256:0000\n"),
                         (0, b'[[],["registry.example.com/owner/airlock-base@sha256:' + b"a" * 64 + b'"]]')])
    monkeypatch.setattr(layers.subprocess, "run", run)
    with pytest.raises(layers.LayerError, match="the harness package inside the built image"):
        layers.build(GOOD)
    assert calls[2][0] == ["docker", "image", "inspect", "--format", INSPECT, "sha256:built"]
    assert removed(calls) == []


def test_a_definition_must_begin_with_the_lanes_base_arg():
    neutral = "ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nRUN true\n"
    assert layers.problems(neutral, "BASE_IMAGE") == []
    assert layers.problems("ARG BASE_IMAGE\nFROM $BASE_IMAGE\n", "BASE_IMAGE") == []
    assert layers.problems("ARG BASE_IMAGE\nFROM ubuntu\n", "BASE_IMAGE") == [
        "the second instruction must be `FROM ${BASE_IMAGE}`, with nothing after it"]


def test_a_definition_beginning_with_airlock_base_is_refused_when_base_arg_is_set():
    assert layers.problems(GOOD, "BASE_IMAGE") == ["must begin with `ARG BASE_IMAGE`, with no default"]


def test_the_build_passes_the_base_image_under_the_lanes_base_arg(monkeypatch):
    neutral = "ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nRUN true\n"
    run, calls = docker([(0, b""), (0, b"sha256:cafe\n"), (0, b"")])
    monkeypatch.setattr(layers.subprocess, "run", run)
    layers.build(neutral, None, "BASE_IMAGE")
    assert calls[0][0][4:] == ["--build-arg", "BASE_IMAGE=airlock-base:dev", "-"]


def test_the_reader_layer_definition_starts_from_the_base_pins_a_json_schema_library_and_copies_nothing():
    text = layers.reader_text()
    assert layers.problems(text) == []
    assert "jsonschema==" in text and "--only-binary :all:" in text
    assert "/opt/airlock" not in text   # the harness is left as the base has it


def test_the_reader_layer_is_named_apart_from_a_lanes_layers_and_follows_the_base_it_is_built_on(monkeypatch):
    reader = layers.reader_tag()
    assert reader.startswith("airlock-reader:") and reader.split(":")[1] == layers.tag(layers.reader_text()).split(":")[1]
    monkeypatch.setattr(image, "inspect", lambda name=None: {**BASE, "id": "sha256:bbbb"})
    assert layers.reader_tag() != reader


def test_build_reader_builds_the_shipped_definition_on_the_base_under_the_reader_name(monkeypatch):
    seen: list[tuple] = []
    monkeypatch.setattr(layers, "build", lambda text, base=None, arg=layers.BASE_ARG, repo=layers.REPO:
                        seen.append((text, base, arg, repo)) or f"{repo}:x")
    assert layers.build_reader("mine:1") == "airlock-reader:x"
    assert seen == [(layers.reader_text(), "mine:1", layers.BASE_ARG, layers.READER_REPO)]
