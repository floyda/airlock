"""Comparing the readers' answers, on the host. An answer is bytes a reader wrote: it is parsed strictly as JSON,
checked against the lane's format by jsonschema in a child process of our own (so a slow pattern can be cut off),
and compared as a JSON value. Nothing a reader wrote is ever run, and every reason given is a fixed word."""
from __future__ import annotations

import json
import multiprocessing
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal

ANSWER_MAX_BYTES = 64 * 1024
UNDECIDED_MAX = 2000          # characters in an undecided paragraph
FORMAT_SECONDS = 2.0          # the most one answer's format check may take
START_SECONDS = 60.0          # the most the format checker may take to start
REASONS = ("missing", "too_large", "not_json", "not_in_format", "format_check_ran_over", "format_check_failed")
_UNSET = object()


@dataclass(frozen=True)
class Refused:
    """No answer that can be compared, and why, in one of REASONS."""
    reason: str

    def __post_init__(self) -> None:
        if self.reason not in REASONS:
            raise ValueError(f"not a reason: {self.reason!r}")


@dataclass(frozen=True)
class Undecided:
    """The reader said the specification does not decide the case, in one paragraph."""
    text: str


def _canon(value: object) -> object:
    """A value as it is compared: each number as a Decimal from its text, and every kind tagged, so that true is
    never 1 and "1" is never 1. Raises RecursionError for a value nested past what can be walked."""
    if isinstance(value, bool) or value is None:
        return ("b", value)
    if isinstance(value, (int, Decimal)):
        return ("n", Decimal(value))
    if isinstance(value, float):
        return ("n", Decimal(repr(value)))
    if isinstance(value, str):
        return ("s", value)
    if isinstance(value, list):
        return ("l", tuple(_canon(each) for each in value))
    if isinstance(value, dict):
        return ("o", {key: _canon(each) for key, each in value.items()})
    raise TypeError(f"not a JSON value: {type(value).__name__}")


@dataclass(frozen=True)
class Value:
    """An answer: the value as parsed (numbers as floats, for the format check), the same value with each number
    exactly as the reader wrote it (Decimal, for what is written), and the form it is compared in."""
    value: object
    canon: object = field(default=_UNSET, compare=False, repr=False)
    exact: object = field(default=_UNSET, compare=False, repr=False)

    def __post_init__(self) -> None:
        if self.canon is _UNSET:
            object.__setattr__(self, "canon", _canon(self.value))
        if self.exact is _UNSET:
            object.__setattr__(self, "exact", self.value)


Answer = Value | Undecided | Refused


def _no_repeats(pairs: list[tuple[str, object]]) -> dict:
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("a key is repeated")
    return dict(pairs)


def _no_constant(name: str) -> object:
    raise ValueError(f"{name} is not JSON")


def sorted_form(canon: object) -> object:
    """A value's compared form with each object's members in name order: two values are equal when the repr of theirs
    is. For looking a value up among many."""
    kind, held = canon
    if kind == "o":
        return kind, tuple(sorted((key, sorted_form(each)) for key, each in held.items()))
    if kind == "l":
        return kind, tuple(sorted_form(each) for each in held)
    return kind, held.normalize() if kind == "n" else held


def parse(data: bytes | None, limit: int | None = ANSWER_MAX_BYTES) -> Answer:
    """One reader's answer to one case, from the bytes it wrote; None when it wrote none. `limit` is the most bytes
    it may be; None when whoever took it out has held it to one."""
    if data is None:
        return Refused("missing")
    if limit is not None and len(data) > limit:
        return Refused("too_large")
    try:
        text = data.decode("utf-8")
        value = json.loads(text, object_pairs_hook=_no_repeats, parse_constant=_no_constant)
        exact = json.loads(text, object_pairs_hook=_no_repeats, parse_constant=_no_constant,
                           parse_float=Decimal, parse_int=Decimal)
        canon = _canon(exact)
        # A lone surrogate (\ud800) is legal in JSON's escapes and is no character: it could be written nowhere.
        json.dumps(value, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError):   # UnicodeError is a ValueError
        return Refused("not_json")
    if (isinstance(value, dict) and list(value) == ["undecided"] and isinstance(value["undecided"], str)
            and 0 < len(value["undecided"]) <= UNDECIDED_MAX):
        return Undecided(value["undecided"])
    return Value(value, canon, exact)


def all_fit(schema: object, answers: Iterable[object]) -> bool:
    """Whether every one of these agreed answers, as JSON values, is in the format. False when the checker cannot
    run, or one answer's check runs past its time: an answer is only ever said to fit when it was found to."""
    with Fits() as fits:
        return fits(schema, answers)


class Fits:
    """all_fit for one set of answers after another, all held to one format, by one child process that is started when
    first needed. One that failed is started again for the next set."""

    def __init__(self) -> None:
        self._checker: FormatChecker | None = None

    def __enter__(self) -> Fits:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._end()

    def _end(self) -> None:
        if self._checker is not None:
            self._checker.__exit__()
            self._checker = None

    def __call__(self, schema: object, answers: Iterable[object]) -> bool:
        try:
            if self._checker is None:
                self._checker = FormatChecker(schema).__enter__()
            # Only held to the format, never compared: the form it would be compared in is not worked out.
            return all(isinstance(self._checker.check(Value(each, canon=None, exact=None)), Value) for each in answers)
        except (RuntimeError, EOFError, OSError, RecursionError):
            self._end()
            return False


def dumps(value: object) -> str:
    """JSON text of a value that may hold Decimals, each written exactly as its digits are: never through a float,
    so 0.10000000000000000001 stays so and 1e400 is never Infinity. Laid out as json.dumps with indent=1."""
    marks: dict[str, str] = {}
    tag = uuid.uuid4().hex

    def held(each: object) -> object:
        if isinstance(each, Decimal):
            mark = f"{tag}-{len(marks)}"
            marks[mark] = str(each)
            return mark
        if isinstance(each, list):
            return [held(item) for item in each]
        if isinstance(each, dict):
            return {key: held(item) for key, item in each.items()}
        return each

    text = json.dumps(held(value), indent=1, ensure_ascii=False)
    for mark, digits in marks.items():
        text = text.replace(f'"{mark}"', digits, 1)
    return text


def _serve(connection, schema: object) -> None:
    """The child: check each value it is sent against the format, and answer True or False. Never fetches a
    reference: the registry refuses every one. Never asserts `format`, so no format code runs."""
    from jsonschema import Draft202012Validator
    from referencing import Registry

    def refuse(uri: str):
        raise LookupError("nothing is fetched")

    validator = Draft202012Validator(schema, registry=Registry(retrieve=refuse))
    connection.send("ready")
    while True:
        try:
            value = connection.recv()
        except EOFError:
            return
        try:
            fits = bool(validator.is_valid(value))
        except Exception:
            fits = False   # a reference that cannot be resolved, a value nested too deeply: not in the format
        connection.send(fits)


class FormatChecker:
    """Checks answers against the format in one child process at a time. An answer whose check runs past `seconds`
    fails with format_check_ran_over; the child is killed and a fresh one started for the next."""

    def __init__(self, schema: object, *, seconds: float = FORMAT_SECONDS) -> None:
        self._schema, self._seconds = schema, seconds
        self._context = multiprocessing.get_context("spawn")
        self._process = None
        self._connection = None

    def __enter__(self) -> FormatChecker:
        self._start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._stop()

    def _start(self) -> None:
        ours, theirs = self._context.Pipe()
        self._process = self._context.Process(target=_serve, args=(theirs, self._schema), daemon=True)
        self._process.start()
        theirs.close()
        self._connection = ours
        try:
            ready = ours.poll(START_SECONDS) and ours.recv() == "ready"
        except (EOFError, OSError):
            ready = False   # the child ended, or its pipe broke, before it was ready
        if not ready:
            self._stop()
            raise RuntimeError("the format checker did not start")

    def _stop(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None
        if self._process is not None:
            if self._process.is_alive():
                self._process.kill()
            self._process.join(5)
            self._process = None

    def check(self, answer: Answer) -> Answer:
        """The answer when it is in the format; else why it fails. Undecided and refused answers come back as
        they are: an undecided paragraph is never held to the format."""
        if not isinstance(answer, Value):
            return answer
        try:
            self._connection.send(answer.value)
            if self._connection.poll(self._seconds):
                return answer if self._connection.recv() else Refused("not_in_format")
            reason = "format_check_ran_over"
        except (EOFError, OSError):
            reason = "format_check_failed"
        self._stop()
        self._start()
        return Refused(reason)


@dataclass(frozen=True)
class Result:
    agreed: dict[str, object] | None   # each case's agreed value, numbers exact (dumps), in case order; None when any case did not agree
    disagreed: list[dict]              # each case that did not agree, with what each reader gave
    undecided: int                     # cases that at least one reader said the specification does not decide
    part: dict[str, object] = field(default_factory=dict)   # the cases that agreed, even when others did not


def _said(reader: int, answer: Answer) -> dict:
    if isinstance(answer, Value):
        return {"reader": reader, "answer": answer.exact}
    if isinstance(answer, Undecided):
        return {"reader": reader, "undecided": answer.text}
    return {"reader": reader, "refused": answer.reason}


def compare(answers: dict[str, list[Answer]]) -> Result:
    """Each case agrees when every reader gave a value and every value is equal as JSON. Readers are numbered
    from 1, in the order given."""
    agreed: dict[str, object] = {}
    disagreed: list[dict] = []
    undecided = 0
    for case in sorted(answers):
        given = answers[case]
        if any(isinstance(each, Undecided) for each in given):
            undecided += 1
        values = [each for each in given if isinstance(each, Value)]
        if given and len(values) == len(given) and all(each.canon == values[0].canon for each in values):
            agreed[case] = values[0].exact
        else:
            disagreed.append({"case": case, "readers": [_said(n, each) for n, each in enumerate(given, start=1)]})
    return Result(None if disagreed else agreed, disagreed, undecided, dict(agreed))
