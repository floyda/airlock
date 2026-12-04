# convert: a currency converter

A command-line program that converts an amount of money from one currency to another, using a rate it asks another program for.

## Running it

```
convert --from <CUR> --to <CUR> <AMOUNT>
```

The arguments come in exactly this order.

- A **currency** is exactly three capital letters `A` to `Z`.
- An **amount** is a plain number: 1 to 12 digits, then optionally a point and 1 or 2 digits. No sign, no exponent, no spaces, and no leading zero unless the whole part is `0`. `10`, `0.5` and `12.34` are amounts; `-1`, `1e3`, `01`, `.5`, `1.` and `1.234` are not.

## The rates command

The environment variable `RATES_CMD` holds the path of a program. `convert` runs it as:

```
<RATES_CMD> <FROM> <TO>
```

On success it prints the rate on standard output, optionally followed by one newline, and exits with status 0. A **rate** is a plain number: 1 to 12 digits, then optionally a point and 1 to 6 digits, with the same rules as an amount otherwise (no sign, no exponent, no spaces, no leading zero unless the whole part is `0`). `1.17`, `0.125` and `190.5` are rates; `01.5`, `+1.17` and `1.17e0` are not, and neither is `1.17` with a space before it or two newlines after it. What it prints on standard error is ignored.

No rate is available when the rates command exits with any status other than 0, prints anything on standard output other than a rate (with at most one trailing newline), cannot be started (for example `RATES_CMD` names a file that does not exist), or has not finished after 5 seconds (it is then stopped).

## Results

**Success.** `convert` prints one line of JSON on standard output, prints nothing on standard error, and exits with status 0:

```json
{"amount": "11.70", "currency": "EUR"}
```

`amount` is a string: the whole part with no leading zeros (`0` when it is zero, no thousands separators), a point, and exactly two digits. `currency` is the `--to` currency. The order of the two members does not matter.

The result is the amount multiplied by the rate, calculated exactly (not in floating point, and exact even for the largest amounts and rates), then rounded to two decimal places. A value exactly halfway between two cents rounds up: `0.125` becomes `0.13`, `0.135` becomes `0.14`.

**Same currency.** When `--from` and `--to` are the same, the amount is unchanged, printed with two decimal places, and the rates command is not run.

**No rate.** When the rates command gives no rate, `convert` prints one line of JSON on standard output, `{"error": "RATE_UNAVAILABLE"}`, and exits with status 1. A rates command that cannot be started or never finishes is this case, not a usage error.

**Usage error.** Wrong arguments, a bad currency, a bad amount, or (when the currencies differ) `RATES_CMD` unset or empty: `convert` prints a message on standard error, prints nothing on standard output, exits with status 2, and does not run the rates command.

## Acceptance criteria

- **AC-01 Output shape.** A successful conversion prints exactly one line of JSON with exactly the members `amount` (a string with two decimal places) and `currency` (the `--to` currency), and exits with status 0.
- **AC-02 Rounding.** The result is the exact product of amount and rate, rounded to two decimal places, with exact halves rounded up.
- **AC-03 Same currency.** When both currencies are the same, the amount is printed unchanged with two decimal places and the rates command is not run.
- **AC-04 Rate source.** When the currencies differ, the rates command is run exactly once, with the `--from` and `--to` currencies as its two arguments, and the rate it prints is the rate used.
- **AC-05 Usage errors.** Every usage error gives exit status 2, a message on standard error, nothing on standard output, and no run of the rates command.
- **AC-06 No rate.** When the rates command exits with a status other than 0, prints anything other than a rate, cannot be started, or has not finished after 5 seconds, `convert` prints `{"error": "RATE_UNAVAILABLE"}` and exits with status 1.
