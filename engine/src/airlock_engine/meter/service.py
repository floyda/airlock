"""The meter as a service. To OpenShell it is supervisor middleware for the model API's host: it is asked
before every request a sandbox makes there, and shown every reply. To the engine it is a small control port.
Both listen on loopback only and take no credentials: OpenShell adds those after the meter has been asked.

Nothing a sandbox sends is logged or kept: bodies are held in memory while they are checked or counted. The log
says only which sandbox and run, and what was booked or could not be."""
from __future__ import annotations

import json
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent import futures
from dataclasses import dataclass, field
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import grpc
from google.protobuf import json_format

from .. import prices
from . import rules
from .pb import extension_pb2 as ext
from .pb import supervisor_middleware_pb2 as pb
from .pb import supervisor_middleware_pb2_grpc as rpc
from .store import ConfigError, Store

MIDDLEWARE = "airlock-meter"            # the name it is registered under at the gateway, and attached by in a policy
GRPC = "127.0.0.1:50651"
CONTROL = "127.0.0.1:50652"
CONTRACT = "openshell.supervisor-middleware.contract"
HTTP_HOOKS = "openshell.supervisor-middleware.http-hooks"
PAYLOAD = 4 * 1024 * 1024               # the largest piece of a body the protocol hands over
CHUNK = 64 * 1024
MESSAGES = rules.MESSAGES
STOP_GRACE_S = 5        # told to stop, the meter lets replies in flight run this long, then cuts and books them
IN_FLIGHT = 8           # the most calls to the model one run may have in flight; the next is refused calls_in_flight
AWAIT_S = 15 * 60       # a call sent on whose reply has not begun by then is taken never to get one, and is booked
AWAIT_STREAM_S = 60     # the same for a streamed call, whose reply's head comes once its prompt is read, before output
# An exchange the gateway ends with UPSTREAM_FAILURE ("rejected or failed before a valid response") this soon after
# its body went on is a connection that failed, and did not reach the model: it is booked nothing. A caller cannot
# bring that reason about: it is the gateway's own word on the upstream side, which only the gateway and the API
# touch; what a caller can do (go away, cancel) ends the exchange with another reason, and is booked high. Not
# observed on the real gateway (2026-12-07): a dropped upstream ended NORMAL there. Kept for a gateway that sends it.
UPSTREAM_GRACE_S = 10
HELD_S = 6 * 3600       # and any call by then, however it stands: a slot a hook never gave back is not held for ever
WORKERS = 256           # hook exchanges at once; a request's stays open to its session_end, a reply's to its end
OPEN_EXCHANGES = 32     # the most of those one sandbox may hold open, on any route; the next is refused calls_in_flight
END = pb.MiddlewareSessionEndReason
CODE = str(Path(__file__).resolve().parents[1])     # the airlock_engine package this meter runs
LOG_EVERY_S = 60        # a log line a caller can make again at will is written at most this often for its run


def _log(line: str) -> None:
    print(f"airlock meter: {line}", file=sys.stderr, flush=True)


def _diagnostics(code: str) -> pb.MiddlewareDiagnostics:
    return pb.MiddlewareDiagnostics(reason_code=code)


def _deny(code: str) -> pb.HttpRequestHookResult:
    return pb.HttpRequestHookResult(deny=pb.HttpDenial(diagnostics=_diagnostics(code)))


def _block(code: str) -> pb.HttpResponseHookResult:
    return pb.HttpResponseHookResult(block_delivery=pb.HttpDenial(diagnostics=_diagnostics(code)))


def _duplex() -> pb.HttpPreflightResult:
    return pb.HttpPreflightResult(inspect=pb.HttpInspect(duplex=pb.HttpDuplexMode()))


def _unread() -> pb.HttpPreflightResult:
    return pb.HttpPreflightResult(continue_without_body=pb.HttpContinue())


@dataclass
class _Call:
    """A call to the model from its request's head to its reply's end: one of its run's calls in flight."""
    run_key: str
    since: float                    # ticks when it was let in
    max_tokens: int | None = None
    model: object = None
    sent: float | None = None       # ticks when its request went on upstream; None while its body is read
    body_bytes: int = 0
    streamed: bool = False
    replying: bool = False
    # Set when its reply is claimed or it leaves the table: its request exchange, kept open for a session_end,
    # need wait no longer, and closes, giving back its hook thread and its place among the sandbox's exchanges.
    settled: threading.Event = field(default_factory=threading.Event)


class Hooks(rpc.SupervisorMiddlewareServicer, rpc.HttpHooksServicer):
    def __init__(self, store: Store, *, ticks: Callable[[], float] = time.monotonic) -> None:
        self._store = store
        self._ticks = ticks
        self.caps: dict[str, float] = {}    # run key -> the hard cap its policy last carried; for `status` only
        self._owed: dict[str, list[tuple[str, float]]] = {}   # run key -> spend delivered and not yet booked
        self._unknown: set[str] = set()     # runs a billed reply of which could not be counted; in memory only
        self._calls: dict[tuple[str, str], _Call] = {}     # (sandbox, request id) -> a call to the model in flight
        # Calls booked with their reply unseen, and what they were booked at: a reply that comes after all is
        # booked for no more than it cost above that.
        self._unseen: dict[tuple[str, str], tuple[_Call, float, float]] = {}
        self._open: dict[str, int] = {}     # sandbox -> hook exchanges it holds open, request or reply, any route
        self._lingering = 0
        self._most: dict[tuple[str, str], dict] = {}    # (run key, price row) -> max_tokens logged, when, held back
        self._said: dict[tuple[str, str], list] = {}    # (kind, run key) -> [ticks last written, lines held back since]
        self._lock = threading.Lock()

    def _note(self, kind: str, run_key: str, line: str) -> None:
        """Log a line of a kind a caller can make again at will (a refused body, a cut stream, an abandoned call)
        at most once every LOG_EVERY_S for its run, each kind, and each reason within a kind, apart, so that the log's size is not the caller's to choose; the next
        line written says how many were held back. What is refused or booked is unchanged."""
        now = self._ticks()
        with self._lock:
            last = self._said.get((kind, run_key))
            if last is not None and now - last[0] < LOG_EVERY_S:
                last[1] += 1
                return
            held = last[1] if last is not None else 0
            self._said[(kind, run_key)] = [now, 0]
        _log(line + (f" ({held} more like it not logged)" if held else ""))

    def _enter(self, sandbox: str) -> bool:
        """Count an exchange open for its sandbox, or say False when it has OPEN_EXCHANGES: one sandbox can then
        hold no more than that many of the meter's threads, whatever it leaves unread."""
        with self._lock:
            if self._open.get(sandbox, 0) >= OPEN_EXCHANGES:
                return False
            self._open[sandbox] = self._open.get(sandbox, 0) + 1
            return True

    def _leave(self, sandbox: str) -> None:
        with self._lock:
            if (left := self._open.get(sandbox, 0) - 1) > 0:
                self._open[sandbox] = left
            else:
                self._open.pop(sandbox, None)

    def open_exchanges(self, sandbox: str) -> int:
        with self._lock:
            return self._open.get(sandbox, 0)

    def sweep(self) -> None:
        """Let go of calls whose hooks never gave them back, so that the table stays small and no run is shut out
        for good; one sent on whose reply never began is booked as it goes, never dropped unbooked."""
        now, gone = self._ticks(), []
        with self._lock:
            for key, call in list(self._calls.items()):
                waited = AWAIT_STREAM_S if call.streamed else AWAIT_S
                if not call.replying and call.sent is not None and now - call.sent > waited:
                    gone.append((key, self._out(key)))
                elif now - call.since > HELD_S:
                    self._out(key)
            for key, (_, _, at) in list(self._unseen.items()):
                if now - at > HELD_S:
                    del self._unseen[key]
            for key, (at, _) in list(self._said.items()):
                if now - at > HELD_S:
                    del self._said[key]
            for key, seen in list(self._most.items()):
                if now - seen["at"] > HELD_S and not seen["held"]:
                    del self._most[key]
        for key, call in gone:
            self._unseen_booked(key, call, output=True, why="no reply began in time")
        self._held_figures()

    def abandon_all(self) -> None:
        """The meter is stopping: every call sent on whose reply has not begun is booked now, or never would be."""
        with self._lock:
            gone = [(key, self._out(key)) for key, call in list(self._calls.items())
                    if not call.replying and call.sent is not None]
        for key, call in gone:
            self._unseen_booked(key, call, output=True, why="the meter stopped first")
        self._held_figures(all_of_them=True)

    def _unseen_booked(self, call_id: tuple[str, str], call: _Call, *, output: bool, why: str) -> None:
        """Book a call whose reply the meter never saw, on the high side, as a stream cut before its message_start
        is: its input from the size of the body sent, and with `output`, what its model could have written since.
        A streamed call is booked for its input alone: its reply's output starts only after its head, which never
        came. A call not streamed keeps `output`: its head comes only when the model has finished, so a caller
        could leave it after the model wrote, unseen (C1)."""
        now = self._ticks()
        usd = self._floor_usd(call, output and not call.streamed)
        with self._lock:
            self._unseen[call_id] = (call, usd, now)
        self._note(f"unseen:{why}", call.run_key,
                   f"{call_id[0]} (run {call.run_key}): a call whose reply was never seen ({why}), booked at ${usd:.4f}")
        self._charge(call.run_key, call_id[0], usd)

    def _asked_for(self, sandbox: str, run_key: str, asked: dict, size: int) -> None:
        """Log what a run's calls ask of a model, once for each model and again only when it asks for more: its
        max_tokens, whether it streams, and its body's size. Numbers and the price row's name only: nothing of the
        body, and not the caller's spelling of the model, so the lines a run can make are bounded by the price table.
        At most one line a minute for each run and row; a larger figure seen meanwhile is held, and written once the
        minute has passed, by the next sweep, or when the meter stops. The margin in docs/meter.md is worked out from
        what Claude Code really sends."""
        name = rules.priced_name(asked.get("model"))
        if name is None:            # refused model_unpriced before it gets here; nothing to say of it
            return
        most, now = rules.max_tokens(asked) or 0, self._ticks()
        line = (f"{sandbox} (run {run_key}): a call to {name}: max_tokens {most}, "
                f"{'streamed' if asked.get('stream') is True else 'not streamed'}, body {size} bytes")
        with self._lock:
            seen = self._most.get((run_key, name))
            if seen is not None and most <= max(seen["logged"], seen["held"][0] if seen["held"] else -1):
                return
            if seen is not None and now - seen["at"] < LOG_EVERY_S:
                seen["held"] = (most, line)
                return
            self._most[(run_key, name)] = {"logged": most, "at": now, "held": None}
        _log(line)

    def _held_figures(self, *, all_of_them: bool = False) -> None:
        """Write the largest max_tokens held back for each run and row, once its minute has passed (or at a stop)."""
        now, due = self._ticks(), []
        with self._lock:
            for seen in self._most.values():
                if seen["held"] and (all_of_them or now - seen["at"] >= LOG_EVERY_S):
                    (most, line), seen["held"] = seen["held"], None
                    seen["logged"], seen["at"] = most, now
                    due.append(line)
        for line in due:
            _log(line)

    def _floor_usd(self, call: _Call, output: bool) -> float:
        """A call whose reply was not read, on the high side: its input from the size of the body sent, priced the
        dearest way input is billed (written to the one-hour cache), and with `output`, what its model could have
        written since it went on."""
        written = rules.cut_output(call.max_tokens, self._ticks() - call.sent) if output else 0
        sent = -(-call.body_bytes // prices.BYTES_PER_TOKEN)
        try:
            return prices.cost(call.model, cache_write=sent, cache_write_1h=sent, output=written)
        except OverflowError:
            return float("inf")

    def _request_ended(self, call_id: tuple[str, str], reason: int) -> None:
        """What the gateway said of a call's request exchange as it closed, the reply not yet begun. UPSTREAM_FAILURE
        is the upstream failing before a valid response: no reply is coming; within UPSTREAM_GRACE_S of the body
        going on the call is booked nothing, later for its input alone. NORMAL, or nothing said, leaves room for a
        reply yet to come: the call stays, until sweep(). Any other end (the sandbox gone, the exchange cancelled) is
        booked as a call cut unseen. Except for NORMAL, its slot is free at once."""
        failed = reason == END.Value("MIDDLEWARE_SESSION_END_REASON_UPSTREAM_FAILURE")
        why = END.Name(reason).removeprefix("MIDDLEWARE_SESSION_END_REASON_").lower() if reason in END.values() else str(reason)
        # Each end that books, or books nothing for a reason, is logged, a line a minute a run and reason.
        with self._lock:
            call = self._calls.get(call_id)
            if call is None or call.replying or call.sent is None:
                return
            waiting = reason in (END.Value("MIDDLEWARE_SESSION_END_REASON_NORMAL"),
                                 END.Value("MIDDLEWARE_SESSION_END_REASON_UNSPECIFIED"))
            at_once = failed and self._ticks() - call.sent <= UPSTREAM_GRACE_S
            if not waiting:
                self._out(call_id)
        # NORMAL is not logged: the real gateway ends every call's request stage so before its reply's head. A call
        # that then gets no reply is logged when sweep() books it.
        if at_once:
            self._note(f"at_once:{why}", call.run_key, f"{call_id[0]} (run {call.run_key}): a call whose upstream failed at once "
                       f"({why}), booked nothing")
        if waiting or at_once:
            return
        self._unseen_booked(call_id, call, output=reason != END.Value("MIDDLEWARE_SESSION_END_REASON_UPSTREAM_FAILURE"),
                            why=f"the request exchange ended: {why}")

    def _admit(self, call_id: tuple[str, str], run_key: str) -> bool:
        """Count a call in flight for its run, or say False when the run has IN_FLIGHT already, or when its id is in
        flight already: ids are the gateway's own, and one that repeated would otherwise be counted once."""
        with self._lock:
            if call_id in self._calls or sum(call.run_key == run_key for call in self._calls.values()) >= IN_FLIGHT:
                return False
            self._calls[call_id] = _Call(run_key, self._ticks())
            return True

    def _sent(self, call_id: tuple[str, str], asked: dict, size: int) -> None:
        with self._lock:
            if call := self._calls.get(call_id):
                call.max_tokens, call.model, call.sent = rules.max_tokens(asked), asked.get("model"), self._ticks()
                call.body_bytes, call.streamed = size, asked.get("stream") is True

    def _claim(self, call_id: tuple[str, str]) -> tuple[_Call | None, float]:
        """The call a reply answers, now replying, and what it was booked at already when its reply was given up
        on; None when the meter never let it in (it was restarted since)."""
        with self._lock:
            if call := self._calls.get(call_id):
                call.replying = True
                call.settled.set()
                return call, 0.0
            if seen := self._unseen.pop(call_id, None):
                return seen[0], seen[1]
            return None, 0.0

    def _let_go(self, call_id: tuple[str, str]) -> None:
        with self._lock:
            self._out(call_id)

    def _out(self, call_id: tuple[str, str]) -> _Call | None:
        """Take a call out of the table, under the lock, and tell its request exchange it may close."""
        if (call := self._calls.pop(call_id, None)) is not None:
            call.settled.set()
        return call

    def lingering(self) -> int:
        """Request exchanges waiting, after their body went on, for a session_end or their reply."""
        with self._lock:
            return self._lingering

    def _linger(self, call_id: tuple[str, str], request_iterator) -> None:
        """After `finish`, wait for what the gateway says of the exchange, but only for as long as the call is in the
        table with no reply claimed. A gateway may keep a request exchange open as long as the sandbox's connection,
        across many calls; each waiting exchange holds a hook thread, so it waits no longer than its call is
        unsettled: at most IN_FLIGHT a run, and within the sandbox's OPEN_EXCHANGES. The rest of the exchange is
        read on a thread of its own, which ends when the exchange does."""
        with self._lock:
            call = self._calls.get(call_id)
            if call is None or call.replying:
                return
            self._lingering += 1
        told: list[int] = []

        def read() -> None:
            try:
                for later in request_iterator:
                    if later.WhichOneof("event") == "session_end":
                        told.append(later.session_end.reason)
                        break
            except Exception:       # the exchange ended under it, as it does once this hook returns
                pass
            call.settled.set()

        threading.Thread(target=read, daemon=True).start()
        try:
            while not call.settled.wait(30):
                self.sweep()        # so that a call nobody else sweeps cannot keep its exchange open
        finally:
            with self._lock:
                self._lingering -= 1
        if told:
            self._request_ended(call_id, told[0])

    def in_flight(self, run_key: str) -> int:
        with self._lock:
            return sum(call.run_key == run_key for call in self._calls.values())

    def _finished(self, usage: rules.Usage, call: _Call | None, began: float, model_call: bool) -> None:
        """A reply has ended. A stream that ended without its message_stop, cut or cancelled, is booked for at least
        what its model could have written in the time it ran; one cut before its message_start, whose input count
        was not read, for as much input as the size of the body that was sent could be."""
        usage.end()
        if usage.unfinished and (model_call or usage.reported):
            usage.floor = rules.cut_output(call.max_tokens if call else None, self._ticks() - began)
            if not usage.started and call is not None:
                usage.input_floor = -(-call.body_bytes // prices.BYTES_PER_TOKEN)
            if usage.model is None and call is not None:
                usage.model = call.model

    def _book(self, run_key: str, sandbox: str, usage: rules.Usage, already: float = 0.0) -> bool:
        """Add a reply's cost to its run, less what its call was `already` booked at. False when it could not be
        written: some of the reply has gone to the worker by then, so the run owes it, and is refused until it is."""
        try:
            usd = usage.usd()
        except Exception:
            usd = float("inf")              # a cost that cannot be worked out is one too big to pay
        if usage.unfinished and usage.countable:   # one that cannot be counted is logged as that instead
            self._note("cut", run_key, f"{sandbox} (run {run_key}): a reply cut off before its end, priced at ${usd:.4f}")
        return self._charge(run_key, sandbox, max(usd - already, 0.0))

    def _charge(self, run_key: str, sandbox: str, usd: float) -> bool:
        if usd <= 0:
            return True
        with self._lock:
            self._owed.setdefault(run_key, []).append((sandbox, usd))
        return self._settle(run_key)

    def _settle(self, run_key: str) -> bool:
        """Write what a run owes. True when it owes nothing now."""
        if run_key not in self._owed:       # the common case, without waiting on a booking that is failing
            return True
        failed = None
        with self._lock:
            owed = self._owed.pop(run_key, [])
            while owed:
                sandbox, usd = owed[0]
                try:
                    self._store.add(run_key, sandbox, usd)
                except Exception as exc:
                    self._owed[run_key] = owed
                    failed = f"{sandbox} (run {run_key}): ${usd:.4f} could not be booked ({type(exc).__name__})"
                    break
                owed.pop(0)
        if failed is None:
            return True
        # Tried again on every request of the run, so held to one line a minute.
        self._note("unbooked", run_key, f"{failed}; meter_fault for the run until it is")
        return False

    def stopped(self, run_key: str) -> str | None:
        """Why the meter refuses every call of a run, or None. Asking is a chance to book what the run owes."""
        if not self._settle(run_key):
            return "meter_fault"
        return "reply_not_countable" if run_key in self._unknown else None

    def held(self) -> set[str]:
        """The runs the meter holds something about in memory: spend owed, or a reply it could not count."""
        with self._lock:
            return set(self._owed) | self._unknown

    def _uncounted(self, run_key: str, sandbox: str, status: int, why: str = "could not be counted") -> bool:
        """A reply the API has billed could not be counted, so what the run has spent is no longer known: it is
        stopped for as long as the meter runs. Error replies are not billed and stop nothing. True when this
        stopped it, and said so."""
        with self._lock:      # held() reads the set under the lock
            if not 200 <= status < 300 or run_key in self._unknown:
                return False
            self._unknown.add(run_key)
        _log(f"{sandbox} (run {run_key}): a reply with status {status} {why}; "
             "reply_not_countable for the run from now on")
        return True

    def Describe(self, request, context):
        both = ((pb.SUPERVISOR_MIDDLEWARE_OPERATION_HTTP_REQUEST, pb.SUPERVISOR_MIDDLEWARE_PHASE_PRE_CREDENTIALS),
                (pb.SUPERVISOR_MIDDLEWARE_OPERATION_HTTP_RESPONSE, pb.SUPERVISOR_MIDDLEWARE_PHASE_PRE_RETURN))
        return pb.MiddlewareManifest(
            name="airlock/meter", service_version="1",
            bindings=[pb.MiddlewareBinding(operation=operation, phase=phase, max_payload_bytes=PAYLOAD)
                      for operation, phase in both],
            extension=ext.PeerMetadata(protocol_version=ext.ProtocolVersion(major=1, minor=0),
                                       implementation_name="airlock/meter", implementation_version="1",
                                       supported_capabilities=[CONTRACT, HTTP_HOOKS],
                                       required_capabilities=[HTTP_HOOKS]))

    def ValidateConfig(self, request, context):
        problem = rules.config_problem(json_format.MessageToDict(request.config))
        return pb.ValidateConfigResponse(valid=problem is None, reason=problem or "")

    # Each hook fails closed by its own hand, not by the gateway's failure setting: the unexpected is a refusal.
    # A deny or a block is a valid result at every point the hooks reach, since each returns straight after
    # its terminal result; were one ever reached after that, the exchange would end in a gRPC error, as before.
    def EvaluateHttpRequestHook(self, request_iterator, context) -> Iterator[pb.HttpRequestHookResult]:
        try:
            yield from self._request(request_iterator)
        except grpc.RpcError:       # the exchange was cancelled or closed: nothing went on, nothing to refuse
            return
        except Exception as exc:
            self._note(f"request_fault:{type(exc).__name__}", "", f"request hook: {type(exc).__name__}; meter_fault")
            yield _deny("meter_fault")

    def EvaluateHttpResponseHook(self, request_iterator, context) -> Iterator[pb.HttpResponseHookResult]:
        seen: dict = {}     # what the preflight showed: path, run key, sandbox, status
        try:
            yield from self._reply(request_iterator, seen)
        except grpc.RpcError:       # cancelled or closed (an interrupted worker, a dropped connection): what was
            return                  # read is booked by `_reply` on its way out, and the run goes on
        except Exception as exc:
            # A model reply that met it was billed, perhaps, and not counted: its run is stopped, in one line.
            if not (seen.get("path") == MESSAGES and 200 <= seen["status"] < 300 and self._uncounted(
                    seen["run_key"], seen["sandbox"], seen["status"], f"met {type(exc).__name__}, meter_fault")):
                self._note(f"reply_fault:{type(exc).__name__}", str(seen.get("run_key", "")),
                           f"reply hook, {seen.get('sandbox', '?')} (run {seen.get('run_key', '?')}): "
                           f"{type(exc).__name__}; meter_fault")
            yield _block("meter_fault")

    def _refusal(self, config: dict, sandbox: str) -> str | None:
        """Why a request of this run, from this sandbox, is refused now, or None."""
        if rules.config_problem(config) is None and not self._settle(config["run_key"]):
            return "meter_fault"
        if config.get("run_key") in self._unknown:
            return "reply_not_countable"
        # The display name, not sandbox_id: the engine names a sandbox before it exists.
        return rules.decide(self._store, config, sandbox)

    def _request(self, request_iterator) -> Iterator[pb.HttpRequestHookResult]:
        """Before a request leaves: is this sandbox still tracked and within its budgets, and, for a call to
        the model, does its body ask only for what a worker may have. The body is held until it has been
        checked, and output is not started before then: the gateway opens the upstream request when it is, so
        for a request refused on its body not even its headers reach the API."""
        held: list[bytes] = []
        size, search = 0, False
        call_id: tuple[str, str] | None = None     # this call's place among its run's calls in flight
        sent = False
        entered = None      # the sandbox this exchange is counted open for
        try:
            for event in request_iterator:
                kind = event.WhichOneof("event")
                if kind == "preflight":
                    self.sweep()
                    head = event.preflight
                    if not self._enter(head.context.sandbox):
                        yield _deny("calls_in_flight")
                        return
                    entered = head.context.sandbox
                    config = json_format.MessageToDict(head.config)
                    search = rules.searching(config)     # the lane's setting, from a policy the sandbox cannot change
                    reason = self._refusal(config, head.context.sandbox)
                    if rules.config_problem(config) is None:
                        self.caps[config["run_key"]] = float(config["hard_usd"])
                    target = head.request.target
                    where = rules.route(target.method, target.path, target.query)
                    if reason is None and where is None:
                        reason = "path_refused"
                    to_model = where == "model"
                    if reason is None and to_model and pb.HTTP_BODY_MODE_DUPLEX not in head.permitted_body_modes:
                        reason = "body_not_inspectable"    # compressed, for one: the caller chose that
                    if reason is None and to_model:
                        if self._admit(wanted := (head.context.sandbox, head.context.request_id), config["run_key"]):
                            call_id = wanted
                        else:
                            reason = "calls_in_flight"
                    if reason is not None:
                        yield _deny(reason)
                        return
                    if not to_model:
                        yield pb.HttpRequestHookResult(preflight_result=_unread())
                        return
                    yield pb.HttpRequestHookResult(preflight_result=_duplex())
                elif kind == "begin":
                    pass    # output starts only once the body has passed: the gateway opens the upstream request then
                elif kind == "input_chunk":
                    size += len(event.input_chunk.data)
                    if size <= rules.MAX_BODY:
                        held.append(event.input_chunk.data)
                elif kind == "input_end":
                    body = b"".join(held)
                    # Decided again: a body may take as long as the sandbox likes to arrive, and the run may have gone
                    # stale, or reached a limit, meanwhile. A new request would be refused; so is this one.
                    reason = self._refusal(config, head.context.sandbox)
                    asked: dict = {}
                    if reason is None:
                        reason, asked = (("body_too_large", {}) if size > rules.MAX_BODY
                                         else rules.read_body(body, search=search))
                    if reason == "body_field_refused":
                        named, others = rules.refused_keys(asked)
                        self._note("body_field_refused", config["run_key"],
                                   f"{head.context.sandbox} (run {config['run_key']}): body_field_refused: top-level key "
                                   f"{', '.join(named) or '(none plainly named)'}" + (f"; {others} more not shown" if others else ""))
                    if reason is not None:
                        yield _deny(reason)
                        return
                    self._asked_for(head.context.sandbox, config["run_key"], asked, len(body))
                    self._sent(call_id, asked, len(body))
                    yield pb.HttpRequestHookResult(output_start=pb.HttpOutputStart())
                    for start in range(0, len(body), CHUNK):
                        yield pb.HttpRequestHookResult(output_chunk=pb.HttpOutputChunk(data=body[start:start + CHUNK]))
                    sent = True     # the whole body has gone on: the call is the reply's to end now
                    yield pb.HttpRequestHookResult(finish=pb.HttpFinish())
                    # Kept open to its session_end, which says how the exchange ended: the one word on a call whose
                    # reply never begins. It is best effort; with none, the call waits for sweep(). Closed as soon as
                    # the reply is claimed or the call is settled otherwise.
                    self._linger(call_id, request_iterator)
                    return
                elif kind == "session_end":
                    return
        finally:
            # Refused, cancelled, or met the unexpected before the whole body went on: the call is not in flight.
            if call_id is not None and not sent:
                self._let_go(call_id)
            if entered is not None:
                self._leave(entered)

    def _reply(self, request_iterator, seen: dict) -> Iterator[pb.HttpResponseHookResult]:
        """As a reply passes: read its token counts and web searches and add what they cost to the sandbox's run.
        The bytes go on unchanged, as they arrive. A reply from the model that cannot be read, or whose search
        count cannot be, is cut off where that shows: what had passed has reached the worker, the rest is
        withheld, what was read is booked, and its run is stopped. Every 2xx reply is read, on any path, and one
        that reports a usage is booked and held to the same rules: a call to the model on a path that got past
        the wall is never free. An error reply is not billed, and is passed on unread."""
        usage: rules.Usage | None = None
        sandbox = run_key = ""
        status = 0
        call_id: tuple[str, str] | None = None
        call: _Call | None = None
        already = 0.0           # what its call was booked at when its reply was given up on, before this came
        entered = None
        began = self._ticks()
        model_call = False
        try:
            for event in request_iterator:
                kind = event.WhichOneof("event")
                if kind == "preflight":
                    shown = event.preflight
                    config = json_format.MessageToDict(shown.config)
                    sandbox, run_key = shown.context.sandbox, str(config.get("run_key", ""))
                    status = shown.response.status_code
                    seen.update(path=shown.response.target.path, run_key=run_key, sandbox=sandbox, status=status)
                    call_id = (sandbox, shown.context.request_id)
                    (call, already), began = self._claim(call_id), self._ticks()
                    model_call = shown.response.target.path == MESSAGES
                    if not self._enter(sandbox):
                        # Ended, not read. One from the model has been billed: it is booked as a call whose reply
                        # was not seen, or, with no call to go by, its run is stopped.
                        if model_call and 200 <= status < 300:
                            if call is not None and call.sent is not None:
                                self._charge(run_key, sandbox, max(self._floor_usd(call, output=True) - already, 0.0))
                            else:
                                self._uncounted(run_key, sandbox, status, "met a sandbox with too many exchanges open")
                        yield _block("calls_in_flight")
                        return
                    entered = sandbox
                    if not 200 <= status < 300:
                        yield pb.HttpResponseHookResult(preflight_result=_unread())
                        return
                    if pb.HTTP_BODY_MODE_DUPLEX not in shown.permitted_body_modes:
                        if not model_call:     # it cannot be read; nothing on another path was asked of the model
                            yield pb.HttpResponseHookResult(preflight_result=_unread())
                            return
                        self._uncounted(run_key, sandbox, status)
                        yield _block("reply_not_countable")
                        return
                    kinds = [each.value for each in shown.response.headers if each.name.lower() == "content-type"]
                    usage = rules.Usage(event_stream=any("text/event-stream" in each for each in kinds))
                    yield pb.HttpResponseHookResult(preflight_result=_duplex())
                elif kind == "begin":
                    yield pb.HttpResponseHookResult(output_start=pb.HttpOutputStart())
                elif kind == "input_chunk":
                    usage.feed(event.input_chunk.data)
                    # On another path a body that is not JSON is not a model's reply: it goes on, uncounted.
                    if not usage.countable and (model_call or usage.reported):     # withheld from here on
                        self._finished(usage, call, began, model_call)
                        reply, usage = usage, None
                        booked = self._book(run_key, sandbox, reply, already)
                        self._uncounted(run_key, sandbox, status)
                        yield _block("reply_not_countable" if booked else "meter_fault")
                        return
                    yield pb.HttpResponseHookResult(output_chunk=pb.HttpOutputChunk(data=event.input_chunk.data))
                elif kind == "input_end":
                    self._finished(usage, call, began, model_call)
                    reply, usage = usage, None
                    if not self._book(run_key, sandbox, reply, already):
                        yield _block("meter_fault")     # not counted, so not completed
                        return
                    if not reply.countable and (model_call or reply.reported):
                        self._uncounted(run_key, sandbox, status)
                        yield _block("reply_not_countable")   # what could be read is counted; the rest could not be
                        return
                    yield pb.HttpResponseHookResult(finish=pb.HttpFinish())
                    return
                elif kind == "session_end":
                    return
        finally:
            # The exchange ended, or was cancelled, before the reply's end: what passed is counted all the same.
            if usage is not None:
                self._finished(usage, call, began, model_call)
                self._book(run_key, sandbox, usage, already)
            if call_id is not None:
                self._let_go(call_id)      # however the reply ended: the call is no longer in flight
            if entered is not None:
                self._leave(entered)


def _burn(store: Store) -> dict:
    """How fast all runs together are spending, in dollars an hour over the last two hours, and the figure worth a message."""
    runs = store.burn()
    return {"usd_per_hour": sum(runs.values()), "limit": store.burn_rate(), "runs": runs}


def _control(store: Store, hooks: Hooks, test_clock: bool, started: float) -> type[BaseHTTPRequestHandler]:
    class Control(BaseHTTPRequestHandler):
        timeout = 5                         # a caller that stalls does not keep a thread

        def _reply(self, code: int, said: dict) -> None:
            body = json.dumps(said).encode()
            self.send_response(code)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _answer(self, act: Callable[[], dict | None]) -> None:
            try:
                said = act()
            except Exception as exc:
                self._reply(500, {"error": type(exc).__name__})     # the type only
                return
            self._reply(404, {"error": "unknown"}) if said is None else self._reply(200, said)

        def do_GET(self) -> None:
            url = urlsplit(self.path)

            def act() -> dict | None:
                if url.path in ("/total", "/status"):
                    hooks.sweep()       # calls abandoned meanwhile are booked before any total is read
                if url.path == "/total":
                    asked = parse_qs(url.query)
                    key = asked.get("run_key", [""])[0]
                    if "sandbox" in asked:
                        return {"usd": store.sandbox_total(key, asked["sandbox"][0])}
                    return {"usd": store.run_total(key)}
                if url.path != "/status":
                    return None
                try:
                    daily, config_error = store.daily_usd(), False
                except ConfigError:
                    daily, config_error = None, True
                stops = {key: hooks.stopped(key) for key in hooks.held()}   # first: it books what it can
                today, caps = store.today(), hooks.caps.copy()
                # Each run with spend today, a cap it was seen with, or a stop: today's dollars, and the run's
                # whole total, on every day, which is what its hard cap counts.
                runs = {key: {"usd": today.get(key, 0.0), "total_usd": store.run_total(key), "hard_usd": caps.get(key),
                              "stopped": stops.get(key)}
                        for key in sorted(set(today) | set(stops) | set(caps))}
                # The folder tells a test's own meter from the installed one, which keeps its books in the real one.
                # When it started, and where its code is: `meter status` says when that code changed since.
                return {"day": store.day(), "state": str(store.folder), "today_usd": store.day_total(), "daily_usd": daily,
                        "burn": _burn(store), "config_error": config_error, "runs": runs, "started": started, "code": CODE,
                        "by_sandbox": True}   # /total answers for one sandbox: an older airlock's meter does not

            self._answer(act)

        def do_POST(self) -> None:
            def act() -> dict | None:
                sent = json.loads(self.rfile.read(min(max(int(self.headers.get("content-length") or 0), 0), 65536)))
                if self.path == "/beat":
                    store.beat(str(sent["sandbox"]), str(sent["run_key"]))
                    store.burning()     # so that a rate back under the figure is seen, whoever asks
                    return {}
                if self.path == "/burning":     # the engine asks at each of its looks, and is told once to tell the owner
                    return {"tell": store.burning(claim=True), **_burn(store)}
                if self.path == "/clock" and test_clock:
                    store.offset_s = float(sent["offset_s"])
                    return {}
                return None

            self._answer(act)

        def log_message(self, *args: object) -> None:
            pass

    return Control


@dataclass
class Running:
    grpc_port: int
    control_port: int
    stop: Callable[..., None]
    hooks: Hooks


def start(store: Store, *, grpc_address: str = GRPC, control_address: str = CONTROL, test_clock: bool = False,
          ticks: Callable[[], float] = time.monotonic) -> Running:
    hooks = Hooks(store, ticks=ticks)
    # A full-size piece of a body and its envelope must fit in one message.
    room = [("grpc.max_receive_message_length", PAYLOAD + (1 << 20)), ("grpc.max_send_message_length", PAYLOAD + (1 << 20))]
    workers = futures.ThreadPoolExecutor(max_workers=WORKERS)
    server = grpc.server(workers, options=room)
    rpc.add_SupervisorMiddlewareServicer_to_server(hooks, server)
    rpc.add_HttpHooksServicer_to_server(hooks, server)
    grpc_port = server.add_insecure_port(grpc_address)
    host, _, port = control_address.rpartition(":")
    control = ThreadingHTTPServer((host, int(port)), _control(store, hooks, test_clock, time.time()))
    server.start()
    threading.Thread(target=control.serve_forever, daemon=True).start()

    def stop(grace: float = 0) -> None:
        """New exchanges are refused at once; those in flight have `grace` seconds, then are cancelled, and each
        hook books what it read on its way out before this returns."""
        control.shutdown()
        control.server_close()
        server.stop(grace).wait()
        workers.shutdown(wait=True)
        hooks.abandon_all()

    return Running(grpc_port, control.server_address[1], stop, hooks)


def serve(store: Store, *, grpc_address: str = GRPC, control_address: str = CONTROL, test_clock: bool = False) -> None:
    """Start the meter and stay up until the process is ended. SIGTERM (launchctl bootout, kickstart -k, logging
    out) stops it in order, so that every reply in flight is booked before it goes."""
    told = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: told.set())
    running = start(store, grpc_address=grpc_address, control_address=control_address, test_clock=test_clock)
    print(f"airlock meter: gateway side on port {running.grpc_port}, control on port {running.control_port}", flush=True)
    if test_clock:
        _log("started with --test-clock: anything on this machine can move its day, and so its daily limit")
    try:
        while not told.wait(1):
            pass
        _log("told to stop; replies in flight are booked first")
    finally:
        running.stop(STOP_GRACE_S)
