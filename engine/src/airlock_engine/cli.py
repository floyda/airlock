"""The `airlock` command. See docs/interfaces.md."""
from __future__ import annotations

import argparse
import os
import re
import signal
import sqlite3
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import airlock_harness
import yaml
from airlock_sandbox import image, layers

from . import checks, contract, control, forge, lane_images, lanes, lessons, person, raised, report, tickets, view, watch
from .context import Services
from .faults import Fault
from .ledger import Ledger, Run
from .summary import judge_line, summarise

SERVICES: Services | None = None   # tests put fakes here; None means the real sandboxes and forge
CODES = {"passed": 0, "failed": 1}  # anything else, stopped included, is 2
HASH = re.compile("[0-9a-f]{64}")
POLL_S = 0.1                        # how often a resume looks for its first new event


class _Version(argparse.Action):
    """airlock's version, the harness's, and the hash of the harness that base images must hold. Worked out when asked."""

    def __call__(self, parser: argparse.ArgumentParser, *given: object) -> None:
        from . import __version__
        print(f"airlock {__version__}\nharness {airlock_harness.__version__}\n"
              f"harness hash {image.harness_hash()} (base images must be built for this one)")
        parser.exit()


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--lanes", type=Path, default=Path("lanes.yaml"), help="the lane file (default: ./lanes.yaml)")
    parser = argparse.ArgumentParser(prog="airlock")
    parser.add_argument("--version", action=_Version, nargs=0,
                        help="the engine's and the harness's versions, and the harness's hash")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", parents=[common], help="check the lane file, its graphs, its tickets and the ledger's chain; "
                        "start nothing").add_argument(
        "--head", metavar="HASH", help="also say where in the ledger's chain this hash is: one a notification, an "
                                       "export or a report gave")
    commands.add_parser("features", parents=[common], help="every optional setting of each lane: on, off or default, "
                        "the release it came in and what it does; start nothing")
    images = commands.add_parser("images", parents=[common], help="build a lane's images from its base branch, or an agreement lane's reader image")
    images.add_argument("--lane", required=True)
    init = commands.add_parser("init", help="write a new project's skeleton (image definitions, contract) and, "
                                            "outside it, a lane file and a tickets folder")
    init.add_argument("dir", type=Path)
    init.add_argument("--lanes", type=Path, required=True,
                      help="where the lane file goes: outside the project's repository")
    init.add_argument("--lane", default="main", help="the lane's name (default: main)")
    init.add_argument("--no-contract", action="store_true",
                      help="write nothing into the project: only the lane file, with its images kept on the host, "
                           "and the tickets folder")
    run = commands.add_parser("run", parents=[common], help="run the lane's tickets one after another, or the named one")
    run.add_argument("--lane", required=True)
    run.add_argument("ticket", nargs="?", help="the ticket to run, or on an agreement lane the chunk to agree")
    run.add_argument("--once", action="store_true",
                     help="end after one run; without it, and with no ticket or chunk named, airlock waits for the pull "
                          "request to be merged or closed and starts the next, until something needs a person")
    run.add_argument("--quiet", action="store_true", help="print only the result")
    run.add_argument("--whole", action="store_true",
                     help="on an agreement lane with recheck, read every case of the chunk again")
    halt = commands.add_parser("stop", parents=[common],
                               help="end the `airlock run` that is following a lane: after the run in flight, or at "
                                    "once while it waits")
    halt.add_argument("--lane", required=True)
    halt.add_argument("--now", action="store_true", help="stop the run in flight too; `airlock resume` carries it on")
    judge = commands.add_parser("judge", parents=[common],
                                help="judge the base branch, or a passed run's branch merged into it, on every "
                                     "criterion the lane has delivered; no worker, no model")
    judge.add_argument("--lane", required=True)
    judge.add_argument("run", nargs="?", help="a passed run whose branch is judged merged into the base branch")
    judge.add_argument("--quiet", action="store_true", help="print only the result")
    judged = commands.add_parser("judged", parents=[common],
                                 help="record a person's verdict on a criterion listed under by_person")
    judged.add_argument("--lane", required=True)
    judged.add_argument("criterion")
    judged.add_argument("verdict", choices=("met", "not_met"))
    judged.add_argument("line", help="one line: what the verdict rests on")
    judged.add_argument("--commit", help="the commit judged; the base branch's tip if none is named")
    judged.add_argument("--also-lane", action="append", default=[], metavar="NAME",
                        help="the verdict counts for this lane too, which builds the same repository; may be given more "
                             "than once. Without it the verdict counts for its own lane only")
    stubbed = commands.add_parser("stubs", parents=[common],
                                  help="try a lane's hidden tests against stub programs and record a pass")
    stubbed.add_argument("--lane", required=True)
    for name, text in (("status", "where a run is"), ("watch", "follow a run as it happens")):
        commands.add_parser(name, parents=[common], help=f"{text}; the latest run if none is named").add_argument("run", nargs="?")
    commands.add_parser("report", parents=[common], help="time, tokens and cost per stage").add_argument("run")
    resume = commands.add_parser("resume", parents=[common], help="carry on a run that stopped or was cut short")
    resume.add_argument("run")
    resume.add_argument("--quiet", action="store_true", help="print only the result")
    resume.add_argument("--usd", type=float, metavar="N", help="for a run that ended on its cost limit: its "
                        "new limit in all, what it has spent included; never above hard_usd")
    more = commands.add_parser("allow", parents=[common],
                               help="raise the limit of a run that is going, for that run alone")
    more.add_argument("run")
    more.add_argument("--usd", type=float, required=True, metavar="N",
                      help="the most the run may spend in all, what it has spent included; never above hard_usd")
    feedback = commands.add_parser("feedback", parents=[common],
                                   help="give a run that ended with a pull request the owner's answer, and carry it on")
    feedback.add_argument("run")
    feedback.add_argument("file", type=Path, help="the owner's words: UTF-8 text, at most 16,000 bytes")
    feedback.add_argument("--usd", type=float, metavar="N", help="a ticket's new limit in all, for this run alone, what it "
                          "has spent included; never above hard_usd")
    feedback.add_argument("--quiet", action="store_true", help="print only the result")
    commands.add_parser("explain", parents=[common],
                        help="explain a handed-back agreement run's disagreements again, into a new file"
                        ).add_argument("run")
    commands.add_parser("list", parents=[common], help="each ticket and the state of its latest run")
    commands.add_parser("spend", parents=[common],
                        help="what this lane file's runs spent, by lane: today, the last 7 days and in all")
    export = commands.add_parser("export", parents=[common],
                                 help="write a run's whole story to one file, to replay; the latest run if none is named")
    export.add_argument("run", nargs="?")
    export.add_argument("--out", type=Path, help="the file to write (default: the run id, here); never over a file")
    export.add_argument("--html", action="store_true", help="write the replay page with the run inside it")
    serve = commands.add_parser("serve", help="show every run in a browser on this machine, and follow a run live")
    serve.add_argument("--lanes", type=Path, action="append",
                       help="a lane file (default: ./lanes.yaml); give it more than once to show several")
    serve.add_argument("--port", type=int, default=8470, help="the port on 127.0.0.1 (default: 8470)")
    shipped = commands.add_parser("skills", help="airlock's Claude Code skills for the owner").add_subparsers(
        dest="skills", required=True)
    listed = shipped.add_parser("list", parents=[common], help="each skill airlock ships, and whether it is installed "
                                "and current")
    listed.add_argument("--project", type=Path, help="look in this folder's .claude/skills as well")
    install = shipped.add_parser("install", parents=[common], help="copy airlock's skills to ~/.claude/skills/airlock-"
                                 "<name>/, or with --project to that folder's .claude/skills; runs nothing")
    install.add_argument("names", nargs="*", metavar="NAME", help="the skills to install; all of them when none is named")
    install.add_argument("--project", type=Path, help="install into this folder's .claude/skills, checked against "
                         "the lane file: never a folder a worker or a reader is handed")
    install.add_argument("--force", action="store_true", help="write over a skill that was changed by hand")
    told = commands.add_parser("notify", parents=[common], help="the lane file's receiver of run notifications")
    told.add_argument("--test", action="store_true", required=True,
                      help="send it one made-up event; nothing is written to the ledger")
    told.add_argument("--lane", required=True, help="the lane the made-up event names")
    told.add_argument("--kind", choices=view.KINDS, default="run_ended", help="the kind of event (default: run_ended)")
    meter = commands.add_parser("meter", help="the optional spend meter at the gateway").add_subparsers(
        dest="meter_command", required=True)
    serve = meter.add_parser("serve", help="run the meter; it must be up before the gateway starts")
    serve.add_argument("--state", type=Path, help="where its books are kept (default: ~/.local/state/airlock)")
    serve.add_argument("--grpc", default="127.0.0.1:50651", help="where the gateway and sandboxes reach it")
    serve.add_argument("--control", default="127.0.0.1:50652", help="where the engine reaches it")
    serve.add_argument("--test-clock", action="store_true", help="let a test move the meter's clock")
    serve.add_argument("--kick-gateway", action="store_true", help="start the gateway's own service once the meter is up")
    meter.add_parser("status", help="today's total, the daily limit, the burn rate, and each run's spend today and on all days, "
                                    "and its hard cap")
    limits = meter.add_parser("limit", help="set the daily limit, or the burn rate worth a message, at once")
    limits.add_argument("--daily", help="dollars a day across everything the meter sees; 0 refuses every call; "
                                        "`none` takes the limit off")
    limits.add_argument("--burn-rate", help="dollars an hour, over the last two hours, across everything the meter sees: "
                                            "above it you are told, and nothing is stopped; `none` takes it off")
    setup = meter.add_parser("install", help="run the meter from login and register it at the gateway; asks first")
    setup.add_argument("--daily", help="set the daily limit while installing: dollars a day; 0 refuses every call; "
                                       "`none` takes the limit off")
    setup.add_argument("--from-worktree", action="store_true",
                       help="install even though this checkout is a linked git worktree that may be removed later")
    setup.add_argument("--yes", action="store_true", help="do not ask")
    takedown = meter.add_parser("uninstall", help="take the meter out of the gateway and stop it; asks first")
    takedown.add_argument("--yes", action="store_true", help="do not ask")
    for each in (setup, takedown):
        each.add_argument("--gateway-config", type=Path, metavar="PATH",
                          help="the config file the gateway loads; by default the one its log says it loaded when "
                               "it last started")
    return parser


def _say(line: str) -> None:
    print(line, flush=True)


def _images(config: lanes.Config, name: str) -> int:
    """Build the lane's dev and run images from the definitions on its base branch; on a joint lane, those of each
    input that names images."""
    if name in config.joint:
        named = [(f"lane {name}: input {key}", f"{key} ", each.images, each.repo)
                 for key, each in config.joint[name].inputs.items() if each.images is not None]
        if not named:
            _say(f"lane {name}: no input names images; its sandboxes start from the airlock base")
            return 0
    elif name in config.agree:
        return _reader_image(config, name)
    elif name in config.lanes:
        lane = config.lanes[name]
        if lane.images is None:
            _say(f"lane {name} names no images; its sandboxes start from the airlock base")
            return 0
        named = [(f"lane {name}", "", lane.images, lane.repo)]
    else:
        return _fail(f"there is no lane {name}")
    on_host = name in config.lanes and config.lanes[name].host_images
    arg = lane_images.base_arg(config.lanes[name]) if name in config.lanes else layers.BASE_ARG
    where_from = "the host" if on_host else "the base branch"
    for where, prefix, images, repo in named:
        for role in ("dev", "run"):
            path = getattr(images, role)
            try:
                # Definitions kept on the host are read there, and the forge is not asked.
                text = (lane_images.read_host(path) if on_host
                        else forge.for_repo(repo).read_file(repo.name, repo.base, path))
            except (forge.Unreachable, Fault, OSError, UnicodeDecodeError) as exc:
                return _fail(f"{where}: images.{role}: {path} could not be read from {where_from}: "
                             f"{watch.one_line(exc, watch.LONG)}")
            if text is None:
                return _fail(f"{where}: images.{role}: {path} is not on {where_from}")
            try:
                _say(f"{prefix}{role}: {layers.build(text, config.base, arg)}")
            except layers.LayerError as exc:
                return _fail(f"{where}: images.{role}: {watch.one_line(exc, watch.LONG)}")
    return 0


def _reader_image(config: lanes.Config, name: str) -> int:
    """Build an agreement lane's own reader layer (agree.image, kept on the host) on airlock's reader layer."""
    definition = config.agree[name].agree.image
    if definition is None:
        _say(f"lane {name} names no reader image; its readers start from airlock's reader layer")
        return 0
    try:
        own = layers.reader_tag(config.base)
    except (layers.LayerError, OSError) as exc:
        return _fail(f"lane {name}: airlock's reader layer: {watch.one_line(exc, watch.LONG)}")
    if why := layers.missing(own):
        return _fail(f"lane {name}: airlock's reader layer: {why}; {lane_images.rebuild_line(config.base)}")
    text = lane_images.read_host(str(definition))
    if text is None:
        return _fail(f"lane {name}: agree.image: {definition} is not there")
    try:
        _say(f"readers: {layers.build(text, own)}")
    except layers.LayerError as exc:
        return _fail(f"lane {name}: agree.image: {watch.one_line(exc, watch.LONG)}")
    return 0


TEMPLATES = Path(__file__).parent / "templates"


def _init(target: Path, lane_file: Path, lane: str, *, contract_files: bool = True) -> int:
    """Write a project's skeleton into target, and the host's files (the lane file and a tickets folder beside it)
    outside it, where no worker's commit can change them. All of it or none: nothing is written in either place
    unless every file can be, and nothing already there is written over or followed through a symbolic link.
    Without contract_files nothing is written into target, and the lane file keeps its images on the host."""
    try:
        reads_back = yaml.safe_load(lane) == lane
    except yaml.YAMLError:
        reads_back = False
    if not reads_back:
        return _fail(f"a lane's name must read as text in YAML: {lane} does not")
    if not tickets.NAME.fullmatch(lane):
        return _fail("a lane's name is 1 to 64 characters from A-Z a-z 0-9 . _ -")
    if lane_file.name in ("", ".", "..") or lane_file.is_dir():
        return _fail("the lane file's path must name a file")
    if lane_file.resolve().is_relative_to(target.resolve()):
        return _fail(f"{lane_file} is inside the project {target}; keep the lane file outside the project's "
                     "repository; nothing was written")
    image = (TEMPLATES / "image.Dockerfile").read_text()
    project = {"images/dev.Dockerfile": image, "images/run.Dockerfile": image,
               "build.sh": (TEMPLATES / "build.sh").read_text(), "PROJECT-CONTRACT.md": contract.document(),
               ".gitignore": ".airlock/\nout/\n"}   # run files and the build's output must never reach the base branch
    text = (TEMPLATES / "lanes.yaml").read_text().replace("@LANE@", lane).replace("@FILE@", lane_file.name)
    if not contract_files:
        project = {}
        text = (text.replace("PROJECT-CONTRACT.md says", "docs/project-contract.md says")
                .replace("build the two images from the base branch", "build the two images kept on this machine")
                .replace("    images:     {dev: images/dev.Dockerfile, run: images/run.Dockerfile}\n",
                         "    images:     {dev: images/dev.Dockerfile, run: images/run.Dockerfile}   # beside this file\n"
                         "    footprint:  {images: host}             # nothing of the tool in the repository\n"))
    host = {lane_file.name: text, "tickets/.gitkeep": ""}
    problems = _init_problems(target, project) + _init_problems(lane_file.parent, host)
    tickets_folder = lane_file.parent / "tickets"
    if tickets_folder.is_dir() and not tickets_folder.is_symlink():
        problems.append(f"{tickets_folder} is already there; nothing was written")
    if problems := sorted(set(problems)):
        return _fail(*problems)
    for folder, files in ((target, project), (lane_file.parent, host)):
        for name, text in files.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text)
    if not contract_files:
        _say(f"wrote {lane_file} with a tickets folder beside it; nothing was written into {target}")
        _say(f"next: write the build command and the .gitignore in {target} yourself, and the two image definitions "
             f"beside {lane_file} (docs/project-contract.md says what each must do); then run `airlock images "
             f"--lanes {lane_file} --lane {lane}` and `airlock check --lanes {lane_file}`")
        return 0
    _say(f"wrote {len(project)} files into {target}, and {lane_file} with a tickets folder beside it")
    _say(f"next: build the base image once with `airlock-sandbox build-image`, then fill in {lane_file} and put "
         f"the spec and the hidden tests where it points, add what the project needs to the two image definitions "
         f"in {target}, commit and push the project, and run `airlock images --lanes {lane_file} --lane {lane}` "
         f"and `airlock check --lanes {lane_file}`")
    return 0


def _init_problems(target: Path, files: dict[str, str]) -> list[str]:
    """Why the files cannot all be written into target, one line each; empty when they can."""
    if target.is_symlink():
        return [f"{target} is a symbolic link; nothing was written"]
    if target.exists() and not target.is_dir():
        return [f"{target} is not a folder; nothing was written"]
    found: list[str] = []
    for name in files:
        here = target
        for part in Path(name).parts:
            here = here / part
            if here.is_symlink():
                found.append(f"{here} is a symbolic link; nothing was written")
                break
            if not here.exists():
                break   # nothing below it exists either
            if here == target / name:
                found.append(f"{here} is already there; nothing was written")
            elif not here.is_dir():
                found.append(f"{here} is not a folder; nothing was written")
                break
    return sorted(set(found))


def _fail(*lines: str) -> int:
    for line in lines:
        print(line, file=sys.stderr)
    return 2


def _ledger(config: lanes.Config) -> Ledger | None:
    """The ledger, opened for reading only, or None when nothing has run yet."""
    path = control.home(config) / "ledger.db"
    return Ledger(path, readonly=True) if path.is_file() else None


def _view(config: lanes.Config, run_id: str, stop: threading.Event, after: int, wait: bool) -> None:
    """Write the run's lines as they come, from its own read-only ledger. With `wait`, from the first event past `after`."""
    ledger = _ledger(config)
    if ledger is None:
        return
    try:
        if wait:
            # A run that ended before has nothing to say about this one until the resume writes: start from there.
            while ledger.next_seq(run_id) - 1 <= after:
                if stop.is_set():
                    return
                time.sleep(POLL_S)
        watch.follow(ledger, run_id, control.home(config) / "runs" / run_id, _say, stop=stop.is_set, after=after)
    except sqlite3.Error as exc:
        # The live view is a convenience: the run goes on, and `airlock watch` can show the rest.
        _say(f"{watch.BLANK} ~ the live view stopped ({type(exc).__name__}); `airlock watch` can show the rest")
    finally:
        ledger.close()


def _live(config: lanes.Config, quiet: bool, after: int = 0, wait: bool = False
          ) -> tuple[Callable[[str], None], Callable[[], None]]:
    """The same view `watch` gives, for a run this process is making. Returns (start it, finish it)."""
    stop = threading.Event()
    threads: list[threading.Thread] = []

    def begin(run_id: str) -> None:
        if quiet:
            return
        thread = threading.Thread(target=_view, args=(config, run_id, stop, after, wait), daemon=True)
        thread.start()
        threads.append(thread)

    def finish() -> None:
        stop.set()
        for thread in threads:
            thread.join(10)

    return begin, finish


def _notify_test(config: lanes.Config, lane: str, kind: str) -> int:
    """Send the receiver one made-up event and say what became of it. Opens no ledger."""
    from . import notify
    if config.notify is None:
        return _fail(f"{config.path} names no notify receiver")
    if lane not in config.lanes and lane not in config.joint and lane not in config.agree:
        return _fail(f"there is no lane {lane}")
    if found := lanes.notify_problems(config):
        return _fail(*found)
    sent = notify.send(config, view.sample(kind, lane))
    if not sent.started:
        _say("could not start")
    elif sent.timed_out:
        _say("timed out")
    else:
        _say(f"exit status {sent.exit_status}")
    return 0 if sent.started and not sent.timed_out and sent.exit_status == 0 else 1


def _ended(run_id: str, result: str, reason: str) -> int:
    _say(f"{run_id}: {result}" + (f": {watch.one_line(reason, watch.LONG)}" if reason else ""))
    return CODES.get(result, 2)


def _follows(config: lanes.Config, lane: str) -> bool:
    from . import follow
    return follow.follows(config, lane)


def _follow(config: lanes.Config, args: argparse.Namespace) -> int:
    """Run the lane's tickets, or its chunks, until something needs a person. Exits as the last run did, 0 when no
    ticket was left or it was asked to stop, and 2 when the next run could not start."""
    from . import follow

    def show(after: int | None) -> follow.Shown:
        return follow.Shown(*_live(config, args.quiet, after=after or 0, wait=after is not None))

    ending = follow.Follower(
        args.lanes, args.lane, whole=args.whole, services=SERVICES, show=show, said=_ended,
        say=(lambda line: None) if args.quiet else _say,
        # To the main thread by name, so that whatever it is waiting in is interrupted, as by SIGTERM from outside.
        interrupt=lambda: signal.pthread_kill(threading.main_thread().ident, signal.SIGTERM)).run()
    done = ending.reason in ("no_ticket_waiting", "asked_to_stop")
    for line in ending.problems:
        print(line, file=sys.stdout if done else sys.stderr, flush=True)
    if not args.quiet:
        _say(f"stopped following {args.lane}: {ending.reason}")
    return 0 if done else CODES.get(ending.result, 2)


def _stop(args: argparse.Namespace) -> int:
    from . import follow
    if not follow.stop(args.lanes, args.lane, now=args.now):
        return _fail(f"no `airlock run` is following lane {args.lane}; nothing was stopped")
    _say(f"asked the `airlock run` following lane {args.lane} to end: " +
         ("now, with any run in flight" if args.now else "after the run in flight, or at once if it is waiting"))
    return 0


def _terminate(signum: int, frame: object) -> None:
    """Turn SIGTERM, and SIGHUP from a closed terminal, into an exit, so that the worker sandbox is closed on the way out."""
    raise SystemExit(128 + signum)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    # A hang-up that is ignored stays ignored: that is how `nohup` keeps a follower alive once its terminal closes.
    previous = {each: signal.signal(each, _terminate) for each in (signal.SIGTERM, signal.SIGHUP)
                if signal.getsignal(each) is not signal.SIG_IGN}
    try:
        return _main(args)
    except (control.CannotStart, lanes.LaneError) as exc:
        return _fail(*exc.problems)
    except (control.Busy, tickets.TicketError) as exc:
        return _fail(str(exc))
    except sqlite3.Error as exc:
        if args.command in ("run", "resume", "allow", "feedback", "judge", "stubs", "judged"):
            return _fail(f"the ledger could not be used: {_plain(exc)}")
        return _fail(f"the ledger cannot be read ({type(exc).__name__})")
    except KeyboardInterrupt:
        if args.command == "watch":
            return 0   # stopping a viewer is not a failure
        if args.command == "judge":
            return _fail("interrupted; judge again")
        if args.command in ("run", "resume", "feedback"):
            return _fail("interrupted; carry on with `airlock resume`")
        return _fail("interrupted")
    finally:
        for each, handler in previous.items():
            signal.signal(each, handler)


def _plain(exc: BaseException) -> str:
    return watch.one_line(f"{type(exc).__name__}: {exc}", watch.LONG)


def _meter(args: argparse.Namespace) -> int:
    from .meter import client, store     # light: the control port's client and the books

    if args.meter_command in ("install", "uninstall"):
        from .meter import install
        machine = install.Machine()
        try:
            if args.meter_command == "install":
                daily = install.parse_daily(args.daily)      # before anything is shown, let alone changed
                install.guard(machine, args.from_worktree)
                install.locate(machine, args.gateway_config)
                lines = install.plan(machine, daily, args.from_worktree)
            else:
                install.locate(machine, args.gateway_config)
                lines = install.unplan(machine)
        except install.InstallError as exc:
            return _fail(str(exc))
        _say(f"airlock meter {args.meter_command} will:")
        for line in lines:
            _say(f"  - {line}")
        if not args.yes:
            try:
                answer = input("Go ahead? [y/N] ")
            except EOFError:
                answer = ""
            if answer.strip().lower() not in ("y", "yes"):
                return _fail("nothing was changed")
        try:
            if args.meter_command == "install":
                install.install(machine, daily=daily, from_worktree=args.from_worktree)
            else:
                install.uninstall(machine)
        except install.InstallError as exc:
            return _fail(str(exc))
        _say("done")
        return 0
    if args.meter_command == "serve":
        from .meter import service       # the one command that needs gRPC
        if args.kick_gateway:
            # For a machine whose gateway does not start itself again: bring it up once the meter is listening.
            import subprocess
            threading.Timer(2.0, lambda: subprocess.run(
                ["launchctl", "kickstart", f"gui/{os.getuid()}/sh.brew.openshell"], capture_output=True)).start()
        service.serve(store.Store(args.state or store.state_dir()), grpc_address=args.grpc,
                      control_address=args.control, test_clock=args.test_clock)
        return 0
    if args.meter_command == "limit":
        from .meter import install           # read as install reads it: 0 refuses everything, `none` in any case
        try:
            daily, burn = install.parse_daily(args.daily), install.parse_burn_rate(args.burn_rate)
        except install.InstallError as exc:
            return _fail(str(exc))
        if daily is None and burn is None:
            return _fail("say what to set: --daily N, --burn-rate N, or both")
        usd = None if daily == "none" else daily
        held = store.Store(store.state_dir())
        try:
            if daily is not None:
                held.set_daily(usd)
            if burn is not None:
                held.set_burn_rate(None if burn == "none" else burn)
        except store.ConfigError:
            return _fail("meter.json cannot be read, so the burn rate was not set; set the daily limit first, with "
                         "`airlock meter limit --daily N`")
        finally:
            held.close()
        if burn is not None:
            _say("burn rate worth a message: none" if burn == "none" else
                 f"burn rate worth a message: above ${burn:.2f} an hour, from now")
        if daily is None:
            return 0
        _say("daily limit: none" if usd is None else
             "daily limit: $0.00, from now: every call is refused" if usd == 0 else f"daily limit: ${usd:.2f}, from now")
        return 0
    from .meter import install
    stale = install.stale_program(install.Machine())
    try:
        said = client.status()
    except client.MeterDown:
        return _fail(f"the meter is not answering at {client.address()}; start it with `airlock meter serve`",
                     *([stale] if stale else []))
    daily = said.get("daily_usd")
    limit = "unreadable; every call is refused" if said.get("config_error") else "none" if daily is None else f"${daily:.2f}"
    _say(f"{said.get('day')}  today: ${said.get('today_usd') or 0:.2f}  daily limit: {limit}")
    if isinstance(burn := said.get("burn"), dict):   # an older airlock's meter keeps none
        _say(f"burn rate: ${burn.get('usd_per_hour') or 0:.2f} an hour over the last two hours  message above: "
             + (f"${burn['limit']:.2f}" if isinstance(burn.get("limit"), (int, float)) else "none set"))
    if (changed := _meter_code_changed(said)) is not None:
        _say(changed)
    # Each run: what it spent today, and on all days, which its hard cap counts.
    for key, each in (said.get("runs") or {}).items():
        cap = each.get("hard_usd")
        stopped = each.get("stopped")
        _say(f"  {watch.one_line(key, 60)}  today ${each.get('usd') or 0:.2f}  all days ${each.get('total_usd') or 0:.2f}"
             + (f"  hard cap ${cap:.2f}" if cap else "")
             + (f"  stopped: {watch.one_line(str(stopped), 40)}" if stopped else ""))
    if stale:
        _say(stale)
    return 0


def _meter_code_changed(said: dict) -> str | None:
    """When the running meter started, and, plainly, when its code on disk is newer than that: it then still runs
    the old code until it is installed again."""
    started, code = said.get("started"), said.get("code")
    if isinstance(started, bool) or not isinstance(started, (int, float)):
        return None
    line = f"meter started {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(started))}"
    try:
        newest = max((each.stat().st_mtime for each in Path(str(code)).rglob("*") if each.suffix in (".py", ".json")),
                     default=0.0)
    except OSError:
        return line
    if newest > started:
        line += ("; its code has changed since the meter started, and it still runs the old code: run "
                 "`airlock meter install` again to restart it")
    return line


def _main(args: argparse.Namespace) -> int:
    if args.command == "meter":
        return _meter(args)
    if args.command == "check":
        found = checks.problems(args.lanes)
        if args.head is not None:
            said, there = _headed(args.lanes, args.head)
            if there:
                _say(said)
            else:
                found.append(said)
        if found:
            code = _fail(*found)
            for note in checks.reading(args.lanes):
                _say(f"note: {note}")
            return code
        _say(f"{args.lanes}: nothing wrong")
        for note in checks.notes(args.lanes):
            _say(f"note: {note}")
        return 0
    if args.command == "init":
        return _init(args.dir, args.lanes, args.lane, contract_files=not args.no_contract)
    if args.command == "skills":
        return _skills(args)
    if args.command == "stop":
        return _stop(args)
    if args.command == "serve":
        return _serve(args.lanes or [Path("lanes.yaml")], args.port)
    config = lanes.load(args.lanes)
    if args.command == "features":
        from . import features
        print(features.text(config), end="")
        return 0
    if args.command == "notify":
        return _notify_test(config, args.lane, args.kind)
    if args.command == "images":
        return _images(config, args.lane)
    if args.command == "run" and not args.once and args.ticket is None and _follows(config, args.lane):
        return _follow(config, args)
    if args.command == "run":
        begin, finish = _live(config, args.quiet)
        try:
            run_id, result, reason = control.start(args.lanes, args.lane, args.ticket, services=SERVICES, on_run=begin,
                                                     whole=args.whole)
        finally:
            finish()
        return _ended(run_id, result, reason)
    if args.command == "judged":
        forges = (lambda repo: SERVICES.forge) if SERVICES is not None else forge.for_repo
        try:
            run_id = person.record(config, args.lane, args.criterion, args.verdict, args.line, commit=args.commit,
                                   also=args.also_lane, forges=forges)
        except person.Refused as exc:
            return _fail(str(exc))
        _say(f"recorded {args.criterion}: {args.verdict} ({run_id})")
        others = [each for each in dict.fromkeys(args.also_lane) if each != args.lane]
        _say(f"it counts for lanes {', '.join([args.lane, *others])}" if others else
             f"it counts for lane {args.lane} only; --also-lane NAME counts it for another lane of the same repository")
        return 0
    if args.command == "stubs":
        from . import maps, proof
        run_id, result, reason = proof.start(config, args.lane, services=SERVICES)
        code = _ended(run_id, result, reason)
        ledger = _ledger(config)
        if ledger is not None:
            try:
                for event in ledger.events(run_id):
                    if event.kind == maps.SAID:
                        _say(event.body["line"])
            finally:
                ledger.close()
        return code
    if args.command == "judge":
        from . import judge
        begin, finish = _live(config, args.quiet)
        try:
            run_id, result, reason = judge.start(args.lanes, args.lane, args.run, services=SERVICES, on_run=begin)
        finally:
            finish()
        code = _ended(run_id, result, reason)
        ledger = _ledger(config)
        if ledger is not None:
            try:
                if (line := judge_line(summarise(ledger.events(run_id)))) is not None:
                    _say(line)
            finally:
                ledger.close()
        return code
    ledger = _ledger(config)
    try:
        return _with_ledger(args, config, ledger)
    finally:
        if ledger is not None:
            ledger.close()


def _headed(path: Path, given: str) -> tuple[str, bool]:
    """Where in the ledger's chain the hash is, in one line, and whether it is there."""
    head = given.strip().lower().removeprefix("sha256:")
    if not HASH.fullmatch(head):
        return "--head takes a link's whole hash: sha256: and 64 hexadecimal digits", False
    try:
        ledger = _ledger(lanes.load(path))
    except lanes.LaneError:
        return "--head could not be looked for: the lane file cannot be used", False
    if ledger is None:
        return "there is no ledger yet, so the hash is not in its chain", False
    try:
        chain, found = ledger.verify(), ledger.find(f"sha256:{head}")
    finally:
        ledger.close()
    if found is None:
        return ("the hash is not in the ledger's chain: this is another ledger, or its rows were changed or removed "
                "after the hash was given"), False
    n, run_id, seq = found
    if n > chain.links:
        return f"the hash is link {n} of the ledger's chain, but the chain is broken before it", False
    what = ("the rows from before the chain was started" if n == 1 and chain.older else
            f"run {run_id}" if seq == 0 else f"event {seq} of {run_id}")
    return f"the hash is link {n} of {chain.links} in the ledger's chain: {what}", True


def _skills(args: argparse.Namespace) -> int:
    from . import skills
    folders = [skills.user_folder()]
    if args.project is not None:
        try:
            config = lanes.load(args.lanes)
        except lanes.LaneError as exc:
            return _fail(f"--project is checked against the lane file, and {args.lanes} cannot be used", *exc.problems)
        if problems := skills.project_problems(config, args.project):
            return _fail(*problems)
        folders = ([skills.project_folder(args.project)] if args.skills == "install"
                   else [*folders, skills.project_folder(args.project)])
    if args.skills == "list":
        words = {"missing": "not installed", "current": "installed and current",
                 "older": "installed, older than the one shipped", "changed": "changed by hand"}
        for name in skills.shipped():
            for folder in folders:
                now = skills.state(folder, name)
                _say(f"{name}: {words[now]}" + (f" in {folder}" if now != "missing" or len(folders) > 1 else ""))
        return 0
    try:
        done = skills.install(folders[0], args.names, force=args.force)
    except skills.SkillError as exc:
        return _fail(*exc.problems)
    except OSError as exc:
        return _fail(f"the skills could not be written: {_plain(exc)}")
    kept = []
    for name, what in done:
        where = folders[0] / f"{skills.PREFIX}{name}"
        if what == "changed":
            kept.append(f"{name} was changed by hand and was left as it is; --force writes over it ({where})")
        elif what == "current":
            _say(f"{name} is installed and current ({where})")
        else:
            _say(f"{what} {name} in {where}")
    for line in kept:
        print(line, file=sys.stderr)
    return 1 if kept else 0


def _clarified(ledger: Ledger | None, run_id: str, config: lanes.Config | None = None) -> None:
    """After feedback on an agreement run: the commit made in the spec's checkout, and the chunks it made stale."""
    if ledger is None:
        return
    given = [event.body.get("clarified") for event in ledger.events(run_id) if event.kind == "feedback"]
    if not given or not isinstance(given[-1], dict):
        return
    made = given[-1]
    _say(f"committed the edit and the note in the spec's checkout as {str(made.get('commit'))[:12]}; "
         "nothing was pushed: push it as after any edit")
    if stale := made.get("stale"):
        _say("the specification changed, so these chunks' answers are now from another spec; agree them again: "
             + ", ".join(stale))
        run = ledger.run(run_id)
        lane = config.agree.get(run.lane) if run is not None and config is not None else None
        if lane is not None and lane.agree.recheck is not None:
            _say(checks.RECHECKED)


def _with_ledger(args: argparse.Namespace, config: lanes.Config, ledger: Ledger | None) -> int:
    if args.command in ("resume", "feedback"):
        known = ledger is not None and ledger.run(args.run) is not None
        seen = ledger.next_seq(args.run) - 1 if known else 0
        begin, finish = _live(config, args.quiet, after=seen, wait=True)
        if known:
            begin(args.run)
        try:
            if args.command == "resume":
                result, reason = control.resume(args.lanes, args.run, services=SERVICES, usd=args.usd)
            else:
                result, reason = control.feedback(args.lanes, args.run, args.file, services=SERVICES, usd=args.usd)
        finally:
            finish()
        if args.command == "feedback":
            _clarified(ledger, args.run, config)
        return _ended(args.run, result, reason)
    if args.command == "allow":
        before, now = control.allow(args.lanes, args.run, args.usd)
        _say(f"run {args.run} may now spend ${now:.2f} in all; it was ${before:.2f}")
        return 0
    if args.command == "list":
        forges = (lambda repo: SERVICES.forge) if SERVICES is not None else forge.for_repo
        print(report.list_text(config, ledger, forges), end="")
        return 0
    if args.command == "spend":
        print(report.spend_text(config, ledger), end="")
        return 0
    if args.command == "explain":
        said = control.explain(args.lanes, args.run, services=SERVICES)
        if said.get("explained"):
            _say(f"explanation: {said['file']}")
            return 0
        from .stages import explain
        why = explain.REASONS.get(said.get("reason"), "the explainer did not finish")
        if said.get("reason") == "error" and said.get("error_type"):
            why += f": {said['error_type']}" + (f"; see {said['error_file']}" if said.get("error_file") else "")
        return _fail(f"not explained: {why}")
    run = _find(ledger, args.run)
    if run is None:
        return _fail(f"there is no run {args.run}" if args.run else "there are no runs yet")
    chain = ledger.verify() if args.command in ("report", "status") else None
    if chain is not None and chain.problem is not None:
        _say(report.chain_text(chain))   # first: a changed event may make what follows wrong, or unreadable
    folder = control.home(config) / "runs" / run.run_id
    running = control.is_locked(folder)
    if args.command == "export":
        from . import replay
        try:
            written = replay.write(config, ledger, run, args.out, html=args.html)
        except replay.ExportError as exc:
            return _fail(str(exc))
        except OSError as exc:
            return _fail(f"the export could not be written: {_plain(exc)}")
        _say(f"wrote {written}")
        return 0
    if args.command == "report":
        from .meter import client       # light: the control port's client; asked only about a metered run
        meter = (SERVICES.meter if SERVICES is not None else None) or client
        forges = (lambda repo: SERVICES.forge) if SERVICES is not None else forge.for_repo
        events = ledger.events(run.run_id)
        said = person.lines(config, ledger, run.lane, forges) if summarise(events).by_person else None
        print(report.report_text(run, events, running=running, meter_total=meter.total, person=said,
                                 waiting=lessons.waiting(control.home(config), run.lane),
                                 sent_back=raised.lane_lines(ledger, run.lane)), end="")
        if chain.problem is None:
            _say(report.chain_text(chain, head=True))
        return 0
    print(report.status_text(run, ledger.events(run.run_id), running=running), end="", flush=True)
    if args.command == "status" and chain.problem is None:
        _say(report.chain_text(chain))
    if args.command == "watch":
        # With no runner working on it, show what there is and leave.
        watch.follow(ledger, run.run_id, folder, _say, stop=lambda: not control.is_locked(folder))
    return 0


def _serve(files: list[Path], port: int) -> int:
    """Serve until Ctrl-C, then end quietly."""
    from . import serve
    configs = [lanes.load(each) for each in files]
    try:
        server = serve.make(configs, port)
    except serve.ServeError as exc:
        return _fail(str(exc))
    _say(f"serving on http://127.0.0.1:{server.server_address[1]}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _find(ledger: Ledger | None, wanted: str | None) -> Run | None:
    """The named run, or the latest one."""
    if ledger is None:
        return None
    if wanted:
        return ledger.run(wanted)
    runs = ledger.runs()
    return runs[-1] if runs else None


if __name__ == "__main__":
    raise SystemExit(main())
