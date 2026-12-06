"""Everything `airlock check` looks at. Nothing is started."""
from __future__ import annotations

from pathlib import Path

from . import graph, lanes, prices, tickets
from .specs import SPECS, setting_problems

BUDGETS = {"iterations"}   # the budgets a loop's max may name


def stage_nodes(parsed: tuple[graph.Node, ...]) -> list[graph.StageNode]:
    found: list[graph.StageNode] = []
    for node in parsed:
        if isinstance(node, graph.StageNode):
            found.append(node)
        elif isinstance(node, graph.Loop):
            found.extend(node.body)
        elif isinstance(node, graph.Choice):
            found.extend(each for each in (*node.converged, *node.exhausted) if isinstance(each, graph.StageNode))
    return found


def problems(path: Path) -> list[str]:
    """Every reason the lane file cannot be run. Empty when it can."""
    try:
        config = lanes.load(path)
    except lanes.LaneError as exc:
        return exc.problems
    found = lanes.problems(config)
    for name, raw in config.graphs.items():
        try:
            parsed = graph.parse(raw)
        except graph.GraphError as exc:
            found += [f"graph {name}{problem}" for problem in exc.problems]
            continue
        found += [f"graph {name}{problem}" for problem in graph.check(parsed, SPECS, BUDGETS)]
        for node in stage_nodes(parsed):
            found += [f"graph {name}: stage {node.stage}: {problem}" for problem in setting_problems(node)]
    for name, lane in config.lanes.items():
        # A lane with no credential has no route to a model, so there is nothing to price.
        if lane.credential is None or lane.graph not in config.graphs:
            continue
        try:
            nodes = stage_nodes(graph.parse(config.graphs[lane.graph]))
        except graph.GraphError:
            continue   # reported above
        for node in nodes:
            model = node.settings.get("model")
            if node.stage in SPECS and SPECS[node.stage].worker and isinstance(model, str) and prices.find(model) is None:
                found.append(f"lane {name}: model {model} has no price; add it to airlock_engine/prices.json")
    for lane in config.lanes.values():
        if not lane.tickets.is_dir() or not (lane.holdouts / "airlock.yaml").is_file():
            continue
        try:
            known = tickets.criteria(lane.holdouts)
        except tickets.TicketError as exc:
            found.append(str(exc))
            continue
        seen: dict[str, str] = {}
        for file in tickets.load_all(lane.tickets):
            try:
                ticket = tickets.load(file)
            except tickets.TicketError as exc:
                found.append(f"{file.name}: {exc}")
                continue
            if ticket.id in seen:
                found.append(f"{file.name}: id {ticket.id} is also used by {seen[ticket.id]}")
            seen.setdefault(ticket.id, file.name)
            found += [f"{file.name}: gate names {each}, which has no hidden tests"
                      for each in ticket.gate if each not in known]
    return found
