import pytest

from airlock_engine import tickets


def test_a_ticket_is_a_header_and_a_body(project):
    ticket = tickets.load(project / "tickets" / "T-001.md")
    assert (ticket.id, ticket.title, ticket.gate) == ("T-001", "Write the thing", ("AC-01", "AC-02"))
    assert ticket.body == "Write the thing described in `spec/SPEC.md`.\n"
    assert ticket.path == project / "tickets" / "T-001.md"


@pytest.mark.parametrize("text, says", [
    ("no header here\n", "header"),
    ("---\nid: T-1\ntitle: x\ngate: [AC-01]\n", "header"),
    ("---\ntitle: x\ngate: [AC-01]\n---\nbody\n", "id"),
    ("---\nid: T-1\ngate: [AC-01]\n---\nbody\n", "title"),
    ("---\nid: T-1\ntitle: x\n---\nbody\n", "gate"),
    ("---\nid: T-1\ntitle: x\ngate: []\n---\nbody\n", "gate"),
    ("---\nid: T-1\ntitle: x\ngate: AC-01\n---\nbody\n", "gate"),
    ("---\nid: T 1\ntitle: x\ngate: [AC-01]\n---\nbody\n", "id"),
    ("---\nid: T-1\ntitle: x\ngate: [AC-01]\nowner: me\n---\nbody\n", "owner"),
    ("---\n- a\n---\nbody\n", "header"),
    ("---\nid: [\n---\nbody\n", "header"),
])
def test_a_malformed_ticket_is_refused(tmp_path, text, says):
    (tmp_path / "t.md").write_text(text)
    with pytest.raises(tickets.TicketError, match=says):
        tickets.load(tmp_path / "t.md")


def test_tickets_are_listed_in_name_order(project):
    (project / "tickets" / "T-010.md").write_text("x")
    (project / "tickets" / "T-002.md").write_text("x")
    (project / "tickets" / "notes.txt").write_text("x")
    assert [p.name for p in tickets.load_all(project / "tickets")] == ["T-001.md", "T-002.md", "T-010.md"]


def test_the_criteria_come_from_the_hidden_tests_manifest(project):
    assert tickets.criteria(project / "holdouts") == {"AC-01", "AC-02", "AC-03"}


def test_a_repeated_gate_entry_is_refused(tmp_path):
    (tmp_path / "t.md").write_text("---\nid: T-1\ntitle: x\ngate: [AC-01, AC-01]\n---\nbody\n")
    with pytest.raises(tickets.TicketError, match="gate"):
        tickets.load(tmp_path / "t.md")


def test_a_ticket_that_is_not_utf8_is_refused(tmp_path):
    (tmp_path / "t.md").write_bytes(b"---\nid: \xff\n---\n")
    with pytest.raises(tickets.TicketError):
        tickets.load(tmp_path / "t.md")


@pytest.mark.parametrize("text", [
    "criteria: [{a: 1}]\n", "project: x\n", "", "- AC-01\n", "criteria: AC-01\n", "criteria: {AC-01: x}\n",
    "criteria: ['']\n", "criteria: [\n",
])
def test_a_bad_manifest_is_refused_naming_the_file(tmp_path, text):
    (tmp_path / "airlock.yaml").write_text(text)
    with pytest.raises(tickets.TicketError, match="airlock.yaml"):
        tickets.criteria(tmp_path)


def test_a_manifest_that_is_not_utf8_or_is_missing_is_refused(tmp_path):
    with pytest.raises(tickets.TicketError, match="airlock.yaml"):
        tickets.criteria(tmp_path)
    (tmp_path / "airlock.yaml").write_bytes(b"criteria: \xff\n")
    with pytest.raises(tickets.TicketError, match="airlock.yaml"):
        tickets.criteria(tmp_path)


def test_a_manifest_that_cannot_be_parsed_is_refused_with_its_place_and_none_of_its_text(tmp_path):
    (tmp_path / "airlock.yaml").write_text('criteria: [AC-01]\nentry_points: {thing: "bin/hidden-words\n')
    with pytest.raises(tickets.TicketError) as caught:
        tickets.criteria(tmp_path)
    assert "airlock.yaml" in str(caught.value) and "at line 3, column 1" in str(caught.value)
    assert "hidden" not in str(caught.value) and "entry_points" not in str(caught.value)
    (tmp_path / "airlock.yaml").write_bytes(b"criteria: [hidden\xff]\n")
    with pytest.raises(tickets.TicketError) as caught:
        tickets.criteria(tmp_path)
    assert "hidden" not in str(caught.value) and "xff" not in str(caught.value)


def test_entry_points_are_the_manifest_s_names_and_paths_in_name_order(tmp_path):
    (tmp_path / "airlock.yaml").write_text("project: thing\ncriteria: [AC-01]\nentry_points:\n  zed: bin/zed\n  alpha: tools/alpha-1.0\n")
    assert tickets.entry_points(tmp_path) == (("alpha", "tools/alpha-1.0"), ("zed", "bin/zed"))


@pytest.mark.parametrize("entry", ["a b: bin/x", "x: ../bin/x", "x: /bin/x", "x: 'bin/x y'", "x: \"bin/`id`\"", "x: 5"])
def test_an_entry_point_that_is_not_a_plain_name_and_path_is_refused_without_quoting_it(tmp_path, entry):
    (tmp_path / "airlock.yaml").write_text(f"project: thing\ncriteria: [AC-01]\nentry_points:\n  {entry}\n")
    with pytest.raises(tickets.TicketError) as caught:
        tickets.entry_points(tmp_path)
    assert str(caught.value).endswith("airlock.yaml: an entry point's name or path is not plain")


@pytest.mark.parametrize("entry", ["x: .", "x: " + "a" * 256, "x: " + "/".join(["a"] * 129)])
def test_an_entry_point_path_of_dot_or_over_255_characters_is_refused(tmp_path, entry):
    (tmp_path / "airlock.yaml").write_text(f"project: thing\ncriteria: [AC-01]\nentry_points:\n  {entry}\n")
    with pytest.raises(tickets.TicketError) as caught:
        tickets.entry_points(tmp_path)
    assert str(caught.value).endswith("airlock.yaml: an entry point's name or path is not plain")


def test_a_manifest_with_more_than_64_entry_points_is_refused(tmp_path):
    many = "".join(f"  p{n}: bin/p{n}\n" for n in range(65))
    (tmp_path / "airlock.yaml").write_text(f"project: thing\ncriteria: [AC-01]\nentry_points:\n{many}")
    with pytest.raises(tickets.TicketError) as caught:
        tickets.entry_points(tmp_path)
    assert str(caught.value).endswith("airlock.yaml: an entry point's name or path is not plain")
    (tmp_path / "airlock.yaml").write_text(f"project: thing\ncriteria: [AC-01]\nentry_points:\n{many[:64 * len(many) // 65]}")
    assert len(tickets.entry_points(tmp_path)) == 64
