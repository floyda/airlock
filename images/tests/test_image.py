from airlock_harness import scorecard
from airlock_sandbox import image


def test_the_sandbox_package_and_the_harness_agree_on_the_harness_hash():
    assert image.harness_hash() == scorecard.source_hash()
