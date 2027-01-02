"""Given to a Python program under trace as its sitecustomize.py: notes each function of the product that runs, and
writes their names when the program ends. It changes nothing the program says or does. The program may run on an older
Python than the harness, so this file keeps to old syntax and imports nothing of the harness's.

A process that starts leaves a file ending .begun, and one that ends in the usual way a file ending .json with the same
name. A .begun alone says that functions were run which nobody noted (os._exit, a kill, an exec)."""
import atexit
import json
import os
import sys
import threading


def _names(code, found):
    """Every named function in a module's code, run or not."""
    for each in code.co_consts:
        if hasattr(each, "co_consts"):
            if not each.co_name.startswith("<"):
                found.add(each.co_name)
            _names(each, found)


def _start(folder, root):
    seen = {}
    state = {}
    root = os.path.realpath(root) + os.sep
    here = os.getcwd()

    def begin():
        seen.clear()
        state["own"] = os.path.join(folder, "%d-%s" % (os.getpid(), os.urandom(8).hex()))
        open(state["own"] + ".begun", "w").close()

    def note(frame, event, arg):
        if event == "call":
            code = frame.f_code
            seen[id(code)] = code

    def inside(name):
        path = os.path.realpath(os.path.join(here, name))
        return path if path.startswith(root) else None

    def end():
        sys.setprofile(None)
        ran, known, files = set(), set(), set()
        for code in list(seen.values()):
            path = inside(code.co_filename)
            if path is not None:
                files.add(path)
                if not code.co_name.startswith("<"):
                    ran.add((path, code.co_name))
        for module in list(sys.modules.values()):
            name = getattr(module, "__file__", None)
            path = inside(name) if isinstance(name, str) else None
            if path is not None:
                files.add(path)
        for path in files:
            try:
                with open(path, "rb") as source:
                    named = set()
                    _names(compile(source.read(), path, "exec"), named)
                known.update((path, each) for each in named)
            except (OSError, SyntaxError, ValueError):
                pass
        with open(state["own"] + ".json", "w") as out:
            json.dump({"files": len(files), "ran": sorted(ran), "known": sorted(known | ran)}, out)

    begin()
    atexit.register(end)
    if hasattr(os, "register_at_fork"):
        os.register_at_fork(after_in_child=begin)
    threading.setprofile(note)
    sys.setprofile(note)


if os.environ.get("AIRLOCK_TRACE_DIR") and os.environ.get("AIRLOCK_TRACE_ROOT"):
    try:
        _start(os.environ["AIRLOCK_TRACE_DIR"], os.environ["AIRLOCK_TRACE_ROOT"])
    except Exception:
        pass   # no trace is left, and the test counts as one that has none
