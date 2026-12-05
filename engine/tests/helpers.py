from pathlib import Path

from airlock_engine import forge, lanes
from airlock_engine.context import Context, Services
from airlock_engine.ledger import Ledger


def make_context(project: Path, *, sandboxes: object = None) -> Context:
    """A run T-001-1 of the toy lane: a real ledger in project/.airlock, the local forge, and no sleeping."""
    config = lanes.load(project / "lanes.yaml")
    ledger = Ledger(project / ".airlock" / "ledger.db")
    run_id = ledger.new_run("T-001", "toy", config.graph_hash("toy"))
    folder = project / ".airlock" / "runs" / run_id
    folder.mkdir(parents=True)
    return Context(run_id=run_id, lane=config.lanes["toy"], ticket_path=project / "tickets" / "T-001.md",
                   folder=folder, ledger=ledger,
                   services=Services(sandboxes=sandboxes, forge=forge.Local(sleep=lambda seconds: None)))
