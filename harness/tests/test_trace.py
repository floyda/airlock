"""`airlock-harness trace`: which functions each hidden test runs, for Node and Python programs that know nothing of it.
The programs here count their own functions too, in a file of their working folder that the test compares."""
import json
import os
import shutil

import pytest
import yaml
from airlock_harness import cli, loader, runner, scorecard, sealed, trace

NODE = shutil.which("node")
NODE_MAIN = """\
#!{node}
import {{ double, unused }} from "../lib/sums.js";
import {{ count, counted }} from "../lib/count.js";
const text = (n) => {{ count("main:text"); return String(n); }};
class Box {{ open(n) {{ count("main:open"); return n; }} }}
function main(args) {{
  count("main:main");
  if (args[0] === "bad") {{ console.log(JSON.stringify({{ ran: counted() }})); process.exit(3); }}
  const n = args[0] === "box" ? new Box().open(4) : double(Number(args[0]));
  const said = text(n);
  console.log(JSON.stringify({{ said, ran: counted() }}));
}}
main(process.argv.slice(2));
"""
NODE_SUMS = """\
import { count } from "./count.js";
export function double(n) { count("sums:double"); return n > 9 ? big(n) : n + n; }
function big(n) { count("sums:big"); return 2 * n; }
export function unused() { return 0; }
"""
NODE_COUNT = "const seen = new Set();\nexport function count(name) { seen.add(name); }\nexport function counted() { return [...seen].sort(); }\n"
PYTHON_MAIN = """\
#!/usr/bin/env python3
import json, os, sys, threading
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import sums
from count import count, counted

class Box:
    def open(self, n):
        count("main:open")
        return n

def text(n):
    count("main:text")
    return str(n)

def beside(found):
    count("main:beside")
    found.append(4)

def main(args):
    count("main:main")
    if args[0] == "bad":
        print(json.dumps({"ran": counted()}))
        sys.exit(3)
    if args[0] == "box":
        n = Box().open(4)
    elif args[0] == "thread":
        found = []
        each = threading.Thread(target=beside, args=(found,))
        each.start()
        each.join()
        n = found[0]
    else:
        n = sums.double(int(args[0]))
    said = text(n)
    print(json.dumps({"said": said, "ran": counted()}))
    if args[0] == "leave":
        os._exit(0)

main(sys.argv[1:])
"""
PYTHON_SUMS = """\
from count import count
def double(n):
    count("sums:double")
    return big(n) if n > 9 else n + n
def big(n):
    count("sums:big")
    return 2 * n
def unused():
    return 0
"""
PYTHON_COUNT = "seen = set()\ndef count(name):\n    seen.add(name)\ndef counted():\n    return sorted(seen)\n"
RUNS = {"small": (["3"], 0, {"main:main", "sums:double", "main:text"}),
        "large": (["12"], 0, {"main:main", "sums:double", "sums:big", "main:text"}),
        "box": (["box"], 0, {"main:main", "main:open", "main:text"}),
        "bad": (["bad"], 3, {"main:main"})}
PLACES = ["main:main", "main:open", "main:text", "sums:big", "sums:double", "sums:unused"]


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


def holdouts(root, tests, **manifest):
    root.mkdir(parents=True, exist_ok=True)
    (root / "scenarios").mkdir(exist_ok=True)
    (root / "airlock.yaml").write_text(yaml.safe_dump(
        {"project": "sums", "criteria": ["AC-01"], "entry_points": {"prog": "bin/main"}, **manifest}))
    for name, (args, exit_, ran) in tests.items():
        expect = {"exit": exit_}
        if ran is not None:
            expect["stdout"] = {"json_has": {"ran": sorted(ran)}}
        (root / "scenarios" / f"{name}.yaml").write_text(yaml.safe_dump(
            {"id": name, "criteria": ["AC-01"], "steps": [{"run": "prog", "args": args, "expect": expect}]}))
    return loader.load(root)


@pytest.fixture
def python(tmp_path):
    put(tmp_path / "build" / "bin" / "main.py", PYTHON_MAIN)
    put(tmp_path / "build" / "lib" / "sums.py", PYTHON_SUMS)
    put(tmp_path / "build" / "lib" / "count.py", PYTHON_COUNT)
    return tmp_path / "build"


@pytest.fixture
def node(tmp_path):
    if NODE is None:
        pytest.skip("needs node")
    build = tmp_path / "build"
    (build / "own").mkdir(parents=True)
    shutil.copy(os.path.realpath(NODE), build / "own" / "node")   # where a sealed program may read it
    put(build / "bin" / "main.js", NODE_MAIN.format(node=build / "own" / "node"))
    put(build / "lib" / "sums.js", NODE_SUMS)
    put(build / "lib" / "count.js", NODE_COUNT)
    (build / "package.json").write_text('{"type": "module"}')
    return build


def wanted(tests, trial=(), places=PLACES):
    return {"tests": list(tests), "trial": list(trial), "places": list(places)}


def ran(said, name):
    found = said["tests"][name]["ran"]
    return None if found is None else {PLACES[number] for number in found}


def check(tmp_path, build, entry):
    given = holdouts(tmp_path / "holdouts", RUNS, entry_points={"prog": entry})
    plain = scorecard.run_suite(given, build, build_label="x", seed=0)
    said = trace.play(given, build, wanted(RUNS))
    for name, (_, exit_, counted) in RUNS.items():
        assert ran(said, name) == counted          # the trace and the program's own counters agree
        assert said["tests"][name]["result"] == "pass" and said["tests"][name]["refused"] == (exit_ != 0)
    assert {each.result for each in plain.scenarios} == {"pass"}   # and the answers are those of an untraced run
    assert set(PLACES) <= set(said["names"])


def test_a_python_program_s_trace_lists_the_functions_its_own_counters_do_and_changes_no_answer(tmp_path, python):
    check(tmp_path, python, "bin/main.py")


def test_a_node_program_s_trace_lists_the_functions_its_own_counters_do_and_changes_no_answer(tmp_path, node):
    check(tmp_path, node, "bin/main.js")


@pytest.mark.skipif(not sealed.available(), reason="needs Landlock")
def test_a_sealed_program_is_traced_and_can_read_neither_the_hidden_tests_nor_another_test_s_trace(tmp_path, python):
    put(python / "bin" / "spy.py", PYTHON_MAIN.replace("main(sys.argv[1:])", """
def look(path):
    try:
        os.listdir(path)
        return "seen"
    except OSError:
        return "refused"
own = os.environ["AIRLOCK_TRACE_DIR"]
print(json.dumps([look(sys.argv[1]), look(os.path.dirname(os.path.dirname(own)))]))"""))
    given = holdouts(tmp_path / "holdouts", {"spy": ([str(tmp_path / "holdouts")], 0, None)}, entry_points={"prog": "bin/spy.py"})
    path = tmp_path / "holdouts" / "scenarios" / "spy.yaml"
    path.write_text(path.read_text().replace("exit: 0", "exit: 0\n    stdout: {json: [refused, refused]}"))
    given = loader.load(tmp_path / "holdouts")
    said = trace.play(given, python, wanted(["spy"], places=["spy:look"]), seal=True)
    assert said["tests"]["spy"] == {"result": "pass", "refused": False, "ran": [0]}


def test_functions_run_in_a_thread_are_listed(tmp_path, python):
    given = holdouts(tmp_path / "holdouts", {"thread": (["thread"], 0, None)}, entry_points={"prog": "bin/main.py"})
    said = trace.play(given, python, wanted(["thread"], places=["main:beside"]))
    assert said["tests"]["thread"]["ran"] == [0]


def test_a_program_that_ends_without_saying_what_it_ran_has_no_trace(tmp_path, python):
    text = (python / "bin" / "main.py").read_text().replace("sums.double(int(args[0]))", "4")
    put(python / "bin" / "main.py", text)
    given = holdouts(tmp_path / "holdouts", {"leave": (["leave"], 0, None)}, entry_points={"prog": "bin/main.py"})
    assert trace.play(given, python, wanted(["leave"]))["tests"]["leave"] == {"result": "pass", "refused": False, "ran": None}


def test_a_program_in_a_language_airlock_cannot_trace_has_no_trace(tmp_path):
    put(tmp_path / "build" / "bin" / "main", "#!/bin/sh\necho hello\n")
    given = holdouts(tmp_path / "holdouts", {"one": ([], 0, None)})
    said = trace.play(given, tmp_path / "build", wanted(["one"]))
    assert said["tests"]["one"] == {"result": "pass", "refused": False, "ran": None} and said["names"] == []


def unloaded(tmp_path, build, entry, name, text):
    put(build / "lib" / name, text)
    places = ["page:shown", "page:drawn", "page:held", "page:gone"]
    given = holdouts(tmp_path / "holdouts", RUNS, entry_points={"prog": entry})
    said = trace.play(given, build, wanted(RUNS, places=places))
    assert all(each["ran"] == [] for each in said["tests"].values())
    return [each for each in places if each in said["names"]]


def test_a_node_function_of_a_file_that_no_test_loads_is_known_by_name_and_one_that_is_nowhere_is_not(tmp_path, node):
    text = "export const shown = (n) => `$${n}`;\nexport async function drawn() {}\nconst held = wrapped(() => 1);\n"
    assert unloaded(tmp_path, node, "bin/main.js", "page.js", text) == ["page:shown", "page:drawn"]


def test_a_python_function_of_a_file_that_no_test_loads_is_known_by_name_and_one_that_is_nowhere_is_not(tmp_path, python):
    text = "def shown(n):\n    return n\nclass A:\n    async def drawn(self): ...\nheld = shown\n"
    assert unloaded(tmp_path, python, "bin/main.py", "page.py", text) == ["page:shown", "page:drawn"]


def test_the_owner_s_own_tracer_is_started_in_the_program_s_place(tmp_path):
    put(tmp_path / "build" / "bin" / "main", "#!/bin/sh\nexit $1\n")
    put(tmp_path / "tracer", '#!/bin/sh\n"$@"\ns=$?\n'
        'echo \'{"files": 1, "ran": [["a/main.sh", "go"]], "known": [["a/main.sh", "stop"]]}\' > "$AIRLOCK_TRACE_DIR/t.json"\nexit $s\n')
    given = holdouts(tmp_path / "holdouts", {"one": (["5"], 5, None)})
    said = trace.play(given, tmp_path / "build", wanted(["one"], places=["main:go", "main:stop"]), own=tmp_path / "tracer")
    assert said["tests"]["one"] == {"result": "pass", "refused": True, "ran": [0]}
    assert said["names"] == ["main:go", "main:stop"]


def test_the_trial_plays_its_tests_in_both_orders_and_then_the_rest(tmp_path, python):
    given = holdouts(tmp_path / "holdouts", RUNS, entry_points={"prog": "bin/main.py"})
    said = trace.play(given, python, wanted(RUNS, trial=["small", "bad"]))
    assert said["trial"] == {"tests": 2, "changed": 0, "passed": 2, "traced": 2} and len(said["tests"]) == 4


def test_a_product_whose_tests_change_one_another_fails_the_trial_and_nothing_more_is_played(tmp_path):
    kept = tmp_path / "kept"
    put(tmp_path / "build" / "bin" / "main.py", f"""#!/usr/bin/env python3
import os, sys
def first(): open({str(kept)!r}, "w").close()
def second(): pass
second() if os.path.exists({str(kept)!r}) else first()
""")
    given = holdouts(tmp_path / "holdouts", {name: ([], 0, None) for name in ("a", "b", "c")},
                     entry_points={"prog": "bin/main.py"})
    said = trace.play(given, tmp_path / "build", wanted("abc", trial="ab"), seal=False)
    assert said["trial"]["changed"] == 1 and said["tests"] == {}


@pytest.mark.parametrize("data", ["not json", "[]", '{"files": 1}', '{"files": 1, "ran": [3]}', '{"result": [{"url": 4}]}'])
def test_a_trace_that_is_not_as_a_tracer_writes_it_is_no_trace(tmp_path, data):
    tracer = trace.Tracer(tmp_path, tmp_path / "hooks")
    folder = tracer.folder(tmp_path, 1)
    (folder / "x.json").write_text(data)
    assert tracer.take(folder) is None and not folder.exists()


def test_a_link_left_in_place_of_a_trace_is_never_followed(tmp_path):
    (tmp_path / "real.json").write_text('{"files": 1, "ran": []}')
    tracer = trace.Tracer(tmp_path, tmp_path / "hooks")
    folder = tracer.folder(tmp_path, 1)
    (folder / "x.json").symlink_to(tmp_path / "real.json")
    assert tracer.take(folder) is None


def test_a_method_goes_by_its_own_name_and_a_file_by_its_name_with_no_folder(tmp_path):
    assert trace.place("/x/src/hour.js", "Box.open") == "hour:open"
    assert trace.place("/x/src/hour.js", "get size") == "hour:size"
    assert trace.place("/x/src/hour.js", "a b:c") is None


def test_the_trace_command_writes_what_was_played(tmp_path, python):
    holdouts(tmp_path / "holdouts", RUNS, entry_points={"prog": "bin/main.py"})
    (tmp_path / "wanted.json").write_text(json.dumps(wanted(["small", "gone"])))
    argv = ["trace", "--holdouts", str(tmp_path / "holdouts"), "--build", str(python), "--wanted", str(tmp_path / "wanted.json"),
            "--out", str(tmp_path / "trace.json")]
    assert cli.main(argv) == 0
    assert list(json.loads((tmp_path / "trace.json").read_text())["tests"]) == ["small"]   # one that is not there is left out
    (tmp_path / "wanted.json").write_text("[]")
    assert cli.main(argv) == 2


def test_a_run_that_is_not_traced_gives_the_program_nothing_of_it(tmp_path):
    put(tmp_path / "build" / "bin" / "main", "#!/bin/sh\nenv | grep -c -e TRACE -e V8 -e PYTHONPATH\n")
    given = holdouts(tmp_path / "holdouts", {"one": ([], 1, None)})
    assert runner.run_scenario(given.scenarios[0], given, tmp_path / "build", tmp_path / "s").result == "pass"
