"""Starts a worker, or resumes the one the run has, with the text for this iteration."""
from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Callable
from pathlib import Path

from airlock_sandbox.openshell import SandboxError
from airlock_sandbox.session import Ran

from .. import burn, contract, crossing, faults, gitio, lane_images, lessons, metered, prices, sessions, tickets, unfinished, watchdog, worker
from ..context import NEAR, STRETCH, CalledOff, Context
from ..faults import Fault
from ..graph import StageNode
from ..lanes import Agreement, inside
from ..meter import client as meter_client
from . import collect


def _line(exc: BaseException) -> str:
    lines = str(exc).strip().splitlines()
    return lines[0] if lines else type(exc).__name__


def _gone(ctx: Context) -> str:
    """Which fault it is when a worker did not finish properly: the sandbox died, or only the worker did."""
    return "worker_lost" if ctx.session is not None and ctx.session.state() else "worker_crashed"


def _whole(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _clean(ctx: Context, value: object) -> object:
    """Text decoded from the worker's output, with the credential gone. The lines were redacted as they came,
    but an escape in the JSON can spell the credential so that only the decoded text holds it."""
    return ctx.session.redact(value.encode()).decode() if isinstance(value, str) else value


KILL_DELETE_S = 20   # each step of the watchdog's stop that asks the gateway (list, delete, list again) is bounded by this


class StillThere(Exception):
    """The worker's sandbox is still listed after a stop."""


def _stopper(ctx: Context, session, saving: unfinished.Saving | None = None,
             spent: Callable[[], bool] = lambda: False):
    """What the watchdog calls to stop a worker. Ends the session (its local exec, so the stage's run returns, and
    the command in the sandbox), then deletes the sandbox within KILL_DELETE_S; raises unless the sandbox is no
    longer listed, and the watchdog tries again on its next tick. A worker that is stopped for money (`spent`), and
    whose work is worth keeping (`saving`), has it taken out in between, once, which holds the deletion up for unfinished.TAKE_S at most."""
    box = ctx.services.sandboxes

    def stop() -> None:
        session.end()
        if saving is not None and spent():
            saving.take()
        box.kill(session.name, timeout=KILL_DELETE_S)
        if session.name in box.names(timeout=KILL_DELETE_S):
            raise StillThere(f"sandbox {session.name} is still listed")

    return stop


def _unstopped(dog: watchdog.Watchdog) -> str:
    """What a fault's detail adds when the watchdog's stop never worked, so the owner sees it."""
    if dog.tripped is None or dog.stopped:
        return ""
    tries = f"{dog.attempts} attempt{'s' if dog.attempts != 1 else ''}"
    return f"; the worker sandbox was still there after {tries} to stop it, and is deleted when the run closes"


def _meter(ctx: Context):
    """The meter's client when the lane's hard cap is at the gateway, else None."""
    if ctx.lane.budgets.cap != "meter":
        return None
    return ctx.services.meter or meter_client


def near(ctx: Context, spent: float) -> None:
    """Tell the owner when what the run has spent is near its limit, or raise the limit where the lane has auto_raise."""
    ctx.near(spent, lambda: sessions.cases_left(ctx) if isinstance(ctx.lane, Agreement) else None)


def add_spent(ctx: Context, before: float) -> None:
    """The stage's cost from here on counts what an earlier try of its worker spent, too."""
    if not before:
        return
    inner, metered = ctx.stage_cost, ctx.metered
    ctx.stage_cost = lambda: before + (float(inner()) if inner is not None else 0.0)
    if metered is not None:
        ctx.metered = before + metered


def given(ctx: Context, node: StageNode) -> dict:
    """Decide, before the stage starts, whether the worker is fresh and what it is told."""
    settings = node.settings
    # A session that never printed its conversation's id has nothing to resume.
    fresh = (ctx.session is None or ctx.session_id is None or settings.get("session", "continue") == "fresh"
             or ctx.session_rounds >= settings.get("fresh_after", ctx.lane.budgets.iterations + 1))
    try:
        crossed = crossing.from_run(ctx.signals, ctx.outputs, ctx.iteration - 1, forge=ctx.lane.repo.forge)
        feedback = crossing.Feedback(ctx.feedback)
    except Exception as exc:
        # A run whose last iteration cannot be read is broken; it must never look like a first round.
        raise Fault("misconfigured", f"what the last iteration found cannot be read: {type(exc).__name__}") from None
    body, build = ctx.ticket().body, ctx.lane.build.command
    try:
        brief = contract.brief(ctx.lane, tickets.entry_points(ctx.lane.holdouts))
    except tickets.TicketError:
        # The manifest's own words are never kept: the fault is fixed text.
        raise Fault("holdouts_faulty", "an entry point in the hidden tests' manifest cannot be told to a worker") from None
    try:
        # The run's own copy, taken by prepare: an edit of the owner's file reaches the lane's next run.
        advice = lessons.kept(ctx.folder, ctx.outputs.get(("prepare", 0), {}).get("lessons_hash"))
    except lessons.Refused as exc:
        raise Fault("misconfigured", str(exc)) from None
    left = unfinished.on_branch(ctx.ledger.events(ctx.run_id)) is not None
    # After feedback every worker is told it, with whatever the last attempt found, through the repair prompt.
    text = (crossing.first_prompt(body, build, brief, advice) if crossed is None and not feedback.rounds and not left
            else crossing.repair_prompt(body, build, crossed, brief, feedback, advice, unfinished=left))
    ctx.plan = {"fresh": fresh, "text": text}
    return {"mode": "fresh" if fresh else "resumed",
            "prompt_hash": "sha256:" + hashlib.sha256(text.encode()).hexdigest(),
            "trajectory": f"trajectory-{ctx.seq}.jsonl"}


SPEC_MAX_FILES = 10_000        # a spec folder is read whole at each fresh worker: `spec: ~` must not be
SPEC_MAX_BYTES = 64 * 2 ** 20


class _Unfit(Exception):
    """The spec folder cannot be handed over; the message is the fixed reason."""


class _TooLarge(_Unfit):
    """The spec folder is past a limit; the message says which."""


def _is_git(name: str) -> bool:
    """A git checkout's own records, `.git` (a folder, or the file a worktree or submodule has), in any letter
    case, since a file system that ignores case takes `.GIT` for the same."""
    return name.casefold() == ".git"


def _spec_files(source: Path) -> list[tuple[str, Path]]:
    """Every file in the spec folder, by relative path, sorted. A link anywhere is refused, not followed: it
    could reach anything on the host. So is anything that is neither a file nor a folder.
    A `.git` anywhere in the folder is left out, never looked inside: it is the checkout's history, not the
    spec, so it is neither handed to a worker nor counted in the spec's hash, and a fetch, push or change of
    branch leaves the hash as it was."""
    found: list[tuple[str, Path]] = []
    total = 0
    try:
        if not stat.S_ISDIR(os.stat(source).st_mode):
            raise _Unfit("it cannot be read")
        for top, folders, files in os.walk(source, onerror=_raise):
            folders[:] = [name for name in folders if not _is_git(name)]   # pruned, so the walk never enters one
            files = [name for name in files if not _is_git(name)]
            for name in (*folders, *files):
                held = os.lstat(Path(top) / name)
                if stat.S_ISLNK(held.st_mode):
                    raise _Unfit("it holds a link")
                if not (stat.S_ISDIR(held.st_mode) or stat.S_ISREG(held.st_mode)):
                    raise _Unfit("it cannot be read")
                if stat.S_ISREG(held.st_mode):
                    total += held.st_size
            found += [((Path(top) / name).relative_to(source).as_posix(), Path(top) / name) for name in files]
            # Counted as the walk goes, so a folder far past a limit is not walked to its end.
            if len(found) > SPEC_MAX_FILES:
                raise _TooLarge(f"over {SPEC_MAX_FILES} files")
            if total > SPEC_MAX_BYTES:
                raise _TooLarge(f"over {SPEC_MAX_BYTES // 2 ** 20} MB")
    except OSError:
        raise _Unfit("it cannot be read") from None
    return sorted(found)


def _raise(exc: OSError) -> None:
    raise exc


def spec_hash(source: Path) -> str:
    """Identifies a spec folder: every file by relative path and bytes, the harness's own construction (any
    `.git` left out, as `_spec_files` says)."""
    digest = hashlib.sha256()
    for relative, path in _spec_files(source):
        digest.update(relative.encode() + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return "sha256:" + digest.hexdigest()


def spec_commit(source: Path) -> str | None:
    """The commit of the checkout the spec folder is in, when nothing in the folder differs from it; else None."""
    try:
        # Ignored files are handed over too, so they count against the commit; asking writes nothing to the index.
        if gitio.git("--no-optional-locks", "status", "--porcelain", "--ignored", "--", ".", cwd=source):
            return None
        return gitio.git("rev-parse", "HEAD", cwd=source)
    except gitio.GitError:
        return None   # not in a checkout, or one with no commit yet


def _copy_spec(source: Path, dest: Path) -> str:
    """Copy the host's spec folder to dest, and return the hash of exactly what was copied."""
    digest = hashlib.sha256()
    dest.mkdir(parents=True, exist_ok=True)
    try:
        for relative, path in _spec_files(source):
            data = path.read_bytes()
            digest.update(relative.encode() + b"\0")
            digest.update(data + b"\0")
            (dest / relative).parent.mkdir(parents=True, exist_ok=True)
            (dest / relative).write_bytes(data)
    except OSError:
        raise _Unfit("it cannot be read") from None
    return "sha256:" + digest.hexdigest()


def _open(ctx: Context, folder: Path, prepared: dict) -> None:
    """Start a fresh worker: the branch as it was last pushed, and the spec as the host keeps it.

    The branch travels as a bundle and is cloned inside the sandbox; the host keeps no working copy of it.
    The spec folder is on the host, outside the repository a worker commits to, so no commit can change what a
    later worker is told; it is the one thing written out here.
    On a metered lane the sandbox is named to the meter before it exists, and its policy carries the run's cap."""
    ctx.drop_session()
    clone, meter = Path(prepared["clone"]), _meter(ctx)
    if inside(ctx.folder, ctx.lane.spec):
        # `airlock check` refuses this; a lane file changed since, or a run folder kept elsewhere, is caught here.
        raise Fault("misconfigured", "the spec folder holds this run's records; nothing was handed to a worker")
    try:
        given = _copy_spec(ctx.lane.spec, folder / "spec")
    except _TooLarge as exc:
        raise Fault("misconfigured", f"the spec folder {ctx.lane.spec} is too large to hand to a worker: {exc}") from None
    except _Unfit as exc:
        # The lane's own fault, for a person.
        raise Fault("misconfigured", f"the spec folder {ctx.lane.spec} cannot be handed to a worker: {exc}") from None
    ctx.spec_given = {"spec_hash": given, "spec_commit": spec_commit(ctx.lane.spec)}
    gitio.bundle(clone, gitio.rev(clone, prepared["branch"]), prepared["branch"], folder / "work.bundle")

    def named(name: str) -> None:
        ctx.event("sandbox_started", {"name": name, "role": "worker"})
        if meter is not None:
            meter.beat(name, ctx.run_key)   # the meter refuses a sandbox nobody named

    images = lane_images.for_run(ctx.lane, clone, prepared["base_commit"], ctx.base_image)
    try:
        ctx.session = ctx.services.sandboxes.open_worker(
            bundle=folder / "work.bundle", branch=prepared["branch"],
            identity=(ctx.lane.commit.name, ctx.lane.commit.email), spec=folder / "spec",
            credential=ctx.lane.credential, on_start=named,
            image=images["dev"], packages=ctx.lane.packages,
            meter={"run_key": ctx.run_key, "hard_usd": ctx.lane.budgets.hard(), "web_search": ctx.lane.web_search}
            if meter is not None else None)
    except meter_client.MeterDown:
        raise Fault("meter_unreachable", "the meter did not answer when the worker sandbox was named") from None
    except SandboxError as exc:
        raise Fault("sandbox_failed", faults.whole(exc)) from None


def counted(ctx: Context, spend: prices.Spend, answered: bool) -> float:
    """What a worker that ended without a figure of its own spent: the meter's when it answered at the end, else the
    larger of the stream's estimate and the last the meter said."""
    if ctx.metered is not None and answered:
        return ctx.metered
    return max(spend.usd, ctx.metered or 0.0)


def _work(ctx: Context, argv: list[str], reader: worker.Reader, spend: prices.Spend,
          limit_usd: float | None = None, saving: unfinished.Saving | None = None,
          room_usd: float | None = None) -> tuple[Ran, bool]:
    """Run the worker to its end or its time limit, watched: its spend, its sandbox, its heartbeat. Returns how
    it ran, and whether the meter answered when it ended (always True on a lane without one): a worker that
    finished is kept when only that last ask goes unanswered, and the next ask, as the next worker starts, stops
    the run if the meter is still quiet.

    On a metered lane the heartbeat also goes to the meter, and each tick asks the meter what the run has cost
    since the last worker stage's count ended: that figure sees a caller the stream does not report. A worker the meter can no longer
    watch is not left to run on the stream's count alone: two ticks in a row without an answer stop it.

    What it has spent is then the meter's figure at the latest tick, and the stream's estimate for the call that was open
    then and any after it (metered.py): the estimate runs high, and alone it would stop a worker well short of the limit.

    limit_usd caps this stage alone, in place of what is left of the run's ticket_usd; the caller sees that it is
    not above what is left. With auto_raise that cap goes up once, near its end: to STRETCH times what it is, and never
    past `room_usd`, what the run has left for the stage. With `saving`, what the worker has done is taken out before a stop for spend deletes it.

    A worker beside others (ctx.apart) is held to what is left with what they spend counted too, and the meter is asked
    for its own sandbox's figure, so that its cost is recorded as its own."""
    session, budget, meter = ctx.session, ctx.limit(), _meter(ctx)
    base, unanswered, count = 0.0, 0, metered.Count()
    capped = limit_usd is not None
    cap = limit_usd or 0.0
    most = min(STRETCH * cap, room_usd) if room_usd is not None and ctx.lane.budgets.auto_raise else cap
    call: list[object] = [None]   # the model call the output is in now, and those in which the meter was asked once more
    asked_in: set[object] = set()
    ctx.metered = None

    def booked() -> float:
        return meter.total(ctx.run_key, session.name) if ctx.apart else meter.total(ctx.run_key)

    if meter is not None:
        try:
            total = booked()
        except meter_client.MeterDown:
            raise Fault("meter_unreachable", "the meter did not answer before the worker started") from None
        # Counted from where the last stage's count ended, not from now: what the meter booked in between (a
        # helper left running, a reply still in flight) is this stage's. Never from above the meter's own total.
        # A sandbox beside others is new and asked for by name: all the meter has for it is this stage's.
        base = 0.0 if ctx.apart else total if ctx.meter_last is None else min(total, ctx.meter_last)

    def running() -> float:
        return count.usd() if meter is not None else spend.usd

    def together() -> float:
        """What the run has spent, this worker and those beside it included."""
        return ctx.spent + running() + ctx.others()

    def held() -> float:
        """The spend that is held to this stage's limit."""
        return running() if capped else together() - ctx.spent

    def held_to() -> float:
        """What this stage may spend, or with those beside it, as its limit is now. Asked before a stop for spend, so
        the meter is asked once more here, at most once in each model call: its last answer can be half a minute old,
        and the stream's estimate for the calls that have ended since runs high. With no answer the estimate stands."""
        nonlocal budget
        if meter is not None and call[0] not in asked_in:
            asked_in.add(call[0])
            try:
                asked = count.asking()
                count.answered(max(booked() - base, 0.0), asked)
            except Exception:
                pass
        raise_near()
        if capped:
            return cap
        budget = ctx.limit()
        return budget - ctx.spent

    def raise_near() -> None:
        """Under auto_raise, put the limit up when most of it is spent: the run's, and that of a stage with its own."""
        nonlocal cap
        if ctx.lane.budgets.auto_raise:
            near(ctx, together())
        if capped and cap < most and held() >= NEAR * cap:
            before, cap = cap, most
            ctx.event("cap_raised", {"stage": reader.stage, "iteration": ctx.iteration, "from_usd": before, "usd": cap})

    def beat() -> None:
        nonlocal unanswered
        alive = None
        try:
            alive = session.beat()   # False: the sandbox's supervisor is not running, so no dead-man's switch
        finally:
            if meter is not None:
                try:
                    meter.beat(session.name, ctx.run_key)
                    asked = count.asking()
                    count.answered(max(booked() - base, 0.0), asked)
                    unanswered = 0
                except Exception:
                    count.unanswered()
                    unanswered += 1
                    if unanswered >= 2:
                        dog.trip("meter")
        if alive is False:
            dog.trip("supervisor")
        dog.spending()   # before the owner is told, which can take a while: a worker past its limit is stopped first
        tell()
        if meter is not None:
            burn.look(ctx, meter)

    def tell() -> None:
        raise_near()
        near(ctx, together())

    ctx.stage_cost = running
    dog = watchdog.Watchdog(limit_usd=limit_usd if capped else budget - ctx.spent,
                            spent=held,
                            healthy=lambda: not session.state(), beat=beat, stop=_stopper(ctx, session, saving, lambda: dog.tripped == "budget"),
                            tick_s=watchdog.TICK_S, more=held_to)

    def on_line(line: bytes) -> None:
        before = spend.usd
        reader.feed(line)
        call[0] = reader.call or call[0]
        count.line(spend.usd - before, reader.call)
        dog.spending()
        tell()   # by the line too: one long reply can pass both marks between two ticks
        if reader.overflow is not None:
            dog.trip("output")

    ran, lost = None, None
    try:
        with dog:
            ctx.dog = dog
            if ctx.called_off:   # called off before there was a watchdog to stop
                dog.trip("called_off")
            if dog.tripped is None:
                ran = session.run(argv, timeout=ctx.lane.budgets.stage_minutes * 60, on_line=on_line)
    except SandboxError as exc:
        lost = exc
    finally:
        ctx.dog = None
        reader.close()
        # Whatever ended the worker, what its output said of the session is kept: airlock spend reads it.
        ctx.event("session_finished", {"stage": reader.stage, "iteration": ctx.iteration,
                                       **{key: session.redact(value.encode()).decode() if isinstance(value, str)
                                          else value for key, value in reader.finished().items()}})
    answered = True
    if meter is not None:
        try:
            if reader.result is None:   # cut off, so a call may have been open
                count.cut_off(lambda: max(booked() - base, 0.0))
            else:
                count.ended(max(booked() - base, 0.0))
        except Exception:
            count.unanswered()
            answered = False   # the last figure heard stands, and the stage says it is not the meter's final one
        ctx.metered = count.usd() if answered else count.meter
        if ctx.apart:
            ctx.tally.metered(count.meter)   # added to the run's meter_last once all of them have ended
        else:
            ctx.meter_last = base + count.meter
    # What the watchdog did comes first: it deleted the sandbox, so whatever the command reported is its doing.
    left = _unstopped(dog)
    if dog.tripped == "called_off":
        raise CalledOff()
    if dog.tripped == "budget":
        raise Fault("over_budget", f"ticket_usd: ${ctx.spent + dog.reached:.2f} of ${budget:.2f} spent{left}",
                    ended_by="budget")
    if dog.tripped == "health":
        raise Fault("worker_lost", f"the worker sandbox stopped being Ready while the worker ran{left}",
                    ended_by="health")
    if dog.tripped == "meter":
        raise Fault("meter_unreachable", f"the meter did not answer two ticks in a row while the worker ran{left}",
                    ended_by="meter")
    if dog.tripped == "supervisor":
        raise Fault("worker_crashed", "the worker sandbox's supervisor was not running, so nothing would end the "
                                      f"worker if the engine died; the worker was stopped{left}", ended_by="supervisor")
    if dog.tripped == "output":
        raise Fault("worker_crashed", f"the worker printed {reader.overflow}; it was stopped{left}", ended_by="output")
    if lost is not None:
        raise Fault(_gone(ctx), _line(lost)) from None
    if reader.result is None and not ran.timed_out and session.stale():
        raise Fault("worker_lost", "no heartbeat reached the sandbox, so the worker was ended there",
                    ended_by="heartbeat")
    return ran, answered


def _keep(ctx: Context, kind: str) -> None:
    """A limit that is not the engine's own ended the worker: the subscription's, or the meter's. Its work is taken out
    before the sandbox goes. At the ticket's own limit the runner has it tested and handed back; at the others the run
    stops, and the worker it is resumed with goes on from the branch."""
    ctx.session.end()
    ctx.saving.take()
    ctx.drop_session()
    if kind == "over_budget":
        return
    try:
        collect.keep(ctx)
    except (Fault, gitio.GitError) as exc:
        # The limit is what must be seen. What was taken out stays in the run's folder.
        ctx.event("work_failed", {"iteration": ctx.iteration, "error": type(exc).__name__})


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    settings, plan, folder = node.settings, ctx.plan, ctx.stage_dir()
    prepared = ctx.out("prepare")
    start = gitio.rev(Path(prepared["clone"]), prepared["branch"])
    if plan["fresh"]:
        _open(ctx, folder, prepared)
    trajectory = ctx.folder / f"trajectory-{ctx.seq}.jsonl"
    spend = prices.Spend()

    def on_call(call: dict) -> None:
        spend.call(call)
        ctx.event("model_call", {"stage": "implement", "iteration": ctx.iteration,
                                 **{key: _clean(ctx, value) for key, value in call.items()}})

    reader = worker.Reader(trajectory, on_call, spend.printed, spend.search_call, gateway=_meter(ctx) is not None,
                           stage="implement")
    ctx.saving = unfinished.Saving(ctx.session, start, folder / "unfinished")
    argv = worker.command(plan["text"], program=settings.get("program", ["claude"]), model=settings.get("model"),
                          max_turns=settings.get("max_turns", 60), resume=None if plan["fresh"] else ctx.session_id,
                          web_search=ctx.lane.web_search, cache=ctx.lane.cache,
                          attribution=getattr(ctx.lane, "footprint", None) is None)
    if any("\0" in arg for arg in argv):
        # Nothing that crosses can hold one; this is the belt to those braces. No command line can carry it.
        raise Fault("misconfigured", "the worker's command line would hold a NUL byte, which no command line "
                                     "can carry; nothing was started")
    # _work sets ctx.stage_cost before the worker starts, and the searches are set here: whatever ends the
    # stage, the runner records both.
    ctx.stage_searches = lambda: spend.searches
    ran, answered = _work(ctx, argv, reader, spend, saving=ctx.saving)
    (folder / "stderr.txt").write_bytes(ctx.session.redact(ran.stderr))
    if kind := reader.fault():
        if kind in unfinished.LIMITS:
            _keep(ctx, kind)
        if reader.denied:
            advice = f"; {meter_client.STOPPED}" if kind == "meter_fault" else ""
            raise Fault(kind, f"refused at the gateway: {reader.reason}{advice}", ended_by="denied")
        raise Fault(kind, "reported by the worker's own output")
    if reader.refused():
        raise Fault("model_refused", faults.declined("do this work", settings.get("model")), ended_by=faults.REFUSED)
    if reader.result is not None and reader.unanswered():
        # No call answered: a setting problem, unless the model's host cannot be reached from here either.
        raise Fault("model_unreachable", f"the worker ran, but {faults.UNREACHABLE}")
    if reader.dropped() and not ran.timed_out:
        # Not tested and not counted: the runner waits for the network and starts the round again, fresh.
        raise Fault("connection_lost", "the worker's own output shows its last model call could not reach the model",
                    ended_by="connection")
    if reader.session_id:
        ctx.session_id = _clean(ctx, reader.session_id)
    output = {"session": ctx.session_id, "mode": "fresh" if plan["fresh"] else "resumed", "exit": ran.exit_code,
              "turns": None, "tool_calls": reader.tool_calls, "output_tokens": 0, "trajectory": str(trajectory),
              "summary": None, "cost_usd": 0.0, "session_cost_usd": ctx.session_cost, "start_commit": start,
              **ctx.spec_given}
    if reader.turned_down():
        # collect stops the run on it when the round has no commit to show.
        output.update({faults.REFUSED: True, "model": settings.get("model")})
    if not answered:
        output["meter_total"] = "unknown"   # the cost is the larger of the stage's figure and the meter's last
    if ran.timed_out:
        # Claude Code reports cost only when it ends. The stage's own count stands in (or the meter's, when that
        # is more), and is added to the conversation's total so the next round's difference does not count it again.
        cost = round(counted(ctx, spend, answered), 6)
        ctx.session_rounds += 1
        ctx.session_cost = round(ctx.session_cost + cost, 6)
        output.update(cost_usd=cost, session_cost_usd=ctx.session_cost, ended_by="time")
        return "timeout", output
    result = reader.result
    if result is None:
        raise Fault(_gone(ctx), f"the worker ended with exit status {ran.exit_code} and no result")
    ctx.session_rounds += 1
    total = result.get("total_cost_usd")
    if isinstance(total, (int, float)) and not isinstance(total, bool):
        # The cost Claude Code reports is a running total for the conversation; this stage's is the difference.
        total = float(total)
        cost, ctx.session_cost = round(max(total - ctx.session_cost, 0.0), 6), total
    else:
        # No figure: the stage's own count stands in, and is added to the conversation's total, as at a timeout.
        cost = round(counted(ctx, spend, answered), 6)
        total = ctx.session_cost = round(ctx.session_cost + cost, 6)
    if ctx.metered is not None:
        cost = max(cost, round(ctx.metered, 6))   # a second caller in the sandbox is in the meter's figure only
    said = result.get("result")
    # What a model says as it declines is no summary of any work: it stays in the trajectory, and is shown nowhere.
    summary = None if reader.turned_down() else folder / "summary.md"
    if summary is not None:
        summary.write_text(_clean(ctx, said if isinstance(said, str) else ""))
    usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    output.update(turns=_whole(result.get("num_turns")), output_tokens=_whole(usage.get("output_tokens")) or 0,
                  summary=str(summary) if summary is not None else None, cost_usd=cost, session_cost_usd=total)
    return "done", output
