"""The words a lane refuses in what a worker commits: plain strings, in any letter case, and criterion ids as whole
words. Nothing here is a regular expression built from the owner's or the worker's text."""
from airlock_engine import words


def test_a_listed_word_matches_in_any_case():
    found = words.Matcher(("airlock", "Hidden tests"), ())
    assert found.first("Built with AIRLOCK today") == "airlock"
    assert found.first("the hidden TESTS said so") == "Hidden tests"
    assert found.first("nothing here") is None


def test_a_criterion_id_matches_only_as_a_whole_word():
    found = words.Matcher((), ("AC-1",))
    assert found.first("covers AC-1 now") == "AC-1"
    assert found.first("(ac-1)") == "AC-1"
    assert found.first("AC-1.") == "AC-1"
    assert found.first("AC-10 and XAC-1 and AC-1_x") is None


def test_redacting_replaces_each_match_with_removed_and_counts_them():
    found = words.Matcher(("airlock",), ("AC-1",))
    assert found.redact("Airlock ran; AC-1 and AC-10 met; airlock again") == (
        "[removed] ran; [removed] and AC-10 met; [removed] again", 3)
    assert found.redact("clean") == ("clean", 0)


def test_letters_whose_lower_case_is_longer_do_not_shift_a_match():
    found = words.Matcher(("worker",), ())
    assert found.redact("İ worker") == ("İ [removed]", 1)


def test_an_empty_matcher_finds_nothing():
    assert not words.Matcher((), ())
    assert words.Matcher((), ()).first("airlock") is None


def test_the_longer_of_two_words_starting_at_one_place_is_removed_whole():
    assert words.Matcher(("air", "airlock"), ()).redact("Built by airlock.") == ("Built by [removed].", 1)


def test_a_word_in_the_owners_list_is_matched_as_plain_text_never_as_a_pattern():
    found = words.Matcher(("a.c", "(x"), ())
    assert found.first("abc") is None and found.first("a.c") == "a.c" and found.first("((x") == "(x"


def test_the_first_match_is_found_quickly_in_a_large_text_with_many_near_misses():
    import time
    text = "AC-10" * 1_000_000 + " AC-1"
    started = time.monotonic()
    assert words.Matcher(("airlock",), tuple(f"AC-{n}" for n in range(1, 51))).first_at(text) == (len(text) - 4, "AC-1")
    assert time.monotonic() - started < 10
