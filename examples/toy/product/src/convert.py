#!/usr/bin/env python3
"""convert: the toy currency converter. See spec/SPEC.md."""
import json
import os
import re
import subprocess
import sys
from decimal import ROUND_HALF_UP, Decimal, localcontext

CURRENCY = re.compile(r"[A-Z]{3}")
AMOUNT = re.compile(r"(0|[1-9][0-9]{0,11})(\.[0-9]{1,2})?")
RATE = re.compile(r"(0|[1-9][0-9]{0,11})(\.[0-9]{1,6})?")


def usage(message: str) -> int:
    print(f"convert: {message}", file=sys.stderr)
    return 2


def lookup(src: str, dst: str) -> Decimal | None:
    """Ask the rates command; None if it has no usable answer."""
    try:
        proc = subprocess.run([os.environ["RATES_CMD"], src, dst], capture_output=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = proc.stdout.decode("ascii", errors="replace").removesuffix("\n")
    if proc.returncode != 0 or not RATE.fullmatch(text):
        return None
    return Decimal(text)


def main(argv: list[str]) -> int:
    if len(argv) != 5 or argv[0] != "--from" or argv[2] != "--to":
        return usage("usage: convert --from CUR --to CUR AMOUNT")
    src, dst, raw = argv[1], argv[3], argv[4]
    if not CURRENCY.fullmatch(src) or not CURRENCY.fullmatch(dst):
        return usage("a currency is three capital letters")
    if not AMOUNT.fullmatch(raw):
        return usage("the amount is a plain number with at most two decimal places")
    amount = Decimal(raw)
    if src != dst:
        if not os.environ.get("RATES_CMD"):
            return usage("RATES_CMD is not set")
        rate = lookup(src, dst)
        if rate is None:
            print(json.dumps({"error": "RATE_UNAVAILABLE"}))
            return 1
        with localcontext(prec=40):  # exact: the product has at most 32 digits
            amount *= rate
    print(json.dumps({"amount": str(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)), "currency": dst}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
