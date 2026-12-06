import re

from airlock_sandbox import paths


def read_only(name: str) -> list[str]:
    text = (paths.POLICIES / name).read_text()
    return [each.strip() for each in re.search(r"read_only: \[(.*)\]", text).group(1).split(",")]


def test_the_worker_may_read_python_and_not_the_harness():
    listed = read_only("worker.yaml")
    assert "/opt/python" in listed and "/opt" not in listed and not any(each.startswith("/opt/airlock") for each in listed)


def test_the_validator_still_reads_the_harness():
    assert "/opt" in read_only("validator.yaml")
