"""An agreement lane's stage after `scenarios`, unless the lane says `judge: false`: the hidden tests just written
judge the base branch of every ticket lane in the lane file that uses them, each as a judge run of its own, with no
worker and no model. The owner learns at once what a spec change broke on the base branch. A lane that has delivered
nothing is skipped. Whatever the judge runs find, this stage gives one signal: it never decides the agreement run."""
from __future__ import annotations

from .. import control, judge
from ..context import Context
from ..graph import StageNode
from ..summary import judge_line, summarise


def _same(left, right) -> bool:
    try:
        return left.resolve() == right.resolve()
    except OSError:
        return left == right


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    config, holdouts = ctx.config, ctx.lane.agree.scenarios.holdouts
    lanes = [name for name, lane in config.lanes.items() if _same(lane.holdouts, holdouts)] if config else []
    judged: list[dict] = []
    for name in lanes:
        try:
            made, result, _ = judge.start(config, name, services=ctx.given)
        except control.CannotStart as exc:
            judged.append({"lane": name, "skipped": "; ".join(exc.problems)})
            continue
        except Exception as exc:   # a judge run that could not be made is the owner's to look at; never this run's
            judged.append({"lane": name, "skipped": f"the judge run could not be made ({type(exc).__name__})"})
            continue
        line = judge_line(summarise(ctx.ledger.events(made)))
        judged.append({"lane": name, "run": made, "result": result, **({"said": line} if line else {})})
    return "judged", {"judged": judged}
