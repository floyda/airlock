# The spend meter

Optional. Without it, airlock still enforces each ticket's budget from its own count of what a worker's stream reports. What that count cannot see is a second program in the sandbox that calls the model and says nothing. The meter can: it sits at the OpenShell gateway, outside every sandbox, and sees every call.

What a worker or a build can and cannot do, with the meter and without it, is set out row by row in `docs/interfaces.md` ("What a worker, or a build, cannot do").

## What it does

- Counts the tokens and web searches of every reply from the model API, by sandbox, and adds up dollars by run and by day; a search is a cent. The figures are kept in `~/.local/state/airlock/meter.db` and survive a restart. Every 2xx reply is read, on any path, and one that reports a `usage` is booked, so a call to the model on a path that got past the wall is never free. A reply billed in `iterations` (a fallback to another model, a server-side compaction) is booked at the larger of their sum, each at its own model, and its top-level figure; a reply whose `usage.speed` says fast mode is booked at twice the table's price, a ceiling. A reply whose counts cannot be read is cut off where that shows (`reply_not_countable`): a streamed reply has partly reached the worker by then, and the rest is withheld. What could be read is booked, and the run is stopped: the API has billed that reply, so what the run has spent is no longer known, and every later call of the run is refused `reply_not_countable` for as long as the meter runs. An error reply from the API (a 429, a 502 page, a 529) is not billed, is passed on unread, and stops nothing.
- Books a stream that ends without its `message_stop`, cut by the caller or cancelled, on the high side, by things the caller does not control: its output is the largest of what the stream reported, one token for every 3 bytes of the text, thinking and tool input it showed, and what the model could have written in the time it ran (400 tokens a second, up to the request's `max_tokens`; with no `max_tokens` known, the time alone). Thinking is billed and need show no bytes, so neither of the first two can be relied on. A 2xx stream cut before its `message_start` was read, which is where the input count comes, is booked for its input from the size of the request's body, at one token for every 3 bytes, which errs high. An honest call that is interrupted is overcounted, by at most the time it ran.
- Refuses a sandbox's calls once its ticket reaches the lane's `hard_usd` (reason `spend_cap_exceeded`), and every sandbox's calls once the day's total reaches the daily limit (`daily_cap_exceeded`).
- Refuses a sandbox the engine has not named, or has not been heard from about for two minutes (`unknown_sandbox`, `heartbeat_stale`). A worker whose engine has died cannot go on spending. A heartbeat up to 5 seconds in the future, after a small step back of the clock, is fresh.
- Decides when a request's head arrives and again when its body has arrived, before anything of it goes on: a request held back while its run went stale, or reached a limit, is refused with the code a new request would get.
- Lets a run have at most 8 calls to the model in flight, from a request's head to its reply's end; the ninth is refused (`calls_in_flight`). A call whose reply has not begun 15 minutes after it went on, or any call after 6 hours, is taken to have ended, so nothing can shut a run out for good.
- Is the wall for paths as well as the gateway. Only the nine method and path pairs of the provider profiles (`images/providers/*.json`) pass, spelt exactly: `POST /v1/messages`, whose body is read and checked, with no query or Claude Code's own `?beta=true`; and eight start-up and telemetry routes, passed unread, with any query. `POST /api/eval/*` matches one further plain path segment. Anything else to the model's host (a trailing slash, `//`, another case, `%` escapes, `..`, `/v1/messages/batches`, another query on the model's path) is refused (`path_refused`), whatever the gateway's own rules would have made of it.
- Refuses a call to the model that declares a remote MCP server, or a server-side tool other than web search, or names a model with no price (`mcp_server_refused`, `server_tool_refused`, `model_unpriced`), or carries a top-level key Claude Code does not send (`body_field_refused`: the keys allowed are those Claude Code 2.1.314 was seen to send, `context_management`, `diagnostics`, `max_tokens`, `messages`, `metadata`, `model`, `output_config`, `stream`, `system`, `thinking`, `thread`, `tools`, and the standard `temperature`, `top_p`, `top_k`, `stop_sequences`, `tool_choice`; so `speed`, `fallbacks`, `service_tier` and `inference_geo` cannot change a call's price unseen). The body of a call to the model is held and checked before anything of the call goes on: the gateway opens no connection to the model's host for a call refused on its body. Web search is allowed only for a lane that has it on (`web_search`, on by default), which the lane's worker policy tells the meter; web fetch, code execution and MCP toolsets never are.
- Fails closed. If the meter is down, the gateway blocks every model call from a metered sandbox, and nothing is spent. If a reply's cost cannot be written to its books, that run's calls are refused (`meter_fault`) until it has been. Both stops, this one and `reply_not_countable`'s, are held in the meter's memory: restarting the meter lifts them (`launchctl kickstart -k gui/$(id -u)/dev.airlock.meter` for the installed service; for one run by hand, stop it and run `airlock meter serve` again). A meter told to stop (SIGTERM: `launchctl bootout`, `kickstart -k`, logging out) refuses new calls at once, gives the replies in flight 5 seconds, then cuts them and books each before it exits. A `meter_fault` stop also lifts once what the run owes can be written, which `airlock meter status` tries each time it is asked. `airlock meter status` prints `stopped:` and the code beside each run the meter has stopped, and the meter's log (`~/.local/state/airlock/meter.err.log`) says why; the engine stops such a run as `meter_fault` with the same advice, and `airlock resume` refuses it while the meter still holds it.

It never sees a credential: the gateway adds those after the meter has been asked. It listens on this machine's loopback address only, with no authentication: anything running as you on this machine can talk to it.

## The limits

| Limit | Set in | Covers |
|---|---|---|
| `hard_usd` | a lane's `budgets` (default: one and a half times `ticket_usd`) | one ticket, across all its rounds, sandboxes and days |
| daily | `airlock meter limit --daily N` (0 refuses every call; `none` takes it off) | everything the meter sees in a calendar day, across all lanes and credentials |

The engine stops a ticket in an orderly way at `ticket_usd`; the meter is the wall behind it. Neither meter limit is exact: a limit is checked when a call arrives and again when its body has, and the call's cost is booked when its reply ends. So a run can pass `hard_usd`, and a day `daily_usd`, by at most the cost of 8 calls in flight, the most one run may have; the day's margin is that for each run live that day.

What one call can cost at most, worked out from `prices.json`, on two assumptions: a prompt that fills a 1,000,000-token context window, all of it written to the one-hour cache, the dearest way to send input; and `max_tokens` of 128,000, all of it written. Per call: (1,000,000 x the one-hour cache price + 128,000 x the output price) / 1,000,000.

| Model | One-hour cache, output (a million) | One call | 8 calls in flight | Prompt sent plainly instead: 8 calls |
|---|---|---|---|---|
| `claude-fable-5-1`, the dearest row | $20, $50 | $20.00 + $6.40 = $26.40 | **$211.20** | $131.20 |
| `claude-sonnet-5-5` | $4, $10 | $4.00 + $1.28 = $5.28 | **$42.24** | $26.24 |

The 128,000 is an assumption, not a recorded figure: which `max_tokens` Claude Code 2.1.314 really sends was not written down when its requests were looked at, and the meter does not limit it. It will be recorded from the first real metered run, and these figures corrected then.

The day turns at local midnight. A run the daily limit stops is stopped, not failed: `airlock resume RUN` carries it on the next day, or at once after `airlock meter limit --daily` raises the limit. `airlock meter status` prints today's total and the daily limit, and for each run what it spent today and on all days (its hard cap counts all days), its hard cap, and whether the meter has stopped it; a run with a cap or a stop is listed even if it spent nothing today. `airlock report` on a metered run shows the meter's all-days total for it beside the ledger's own figure. A run is named to the meter by a key the engine makes when the run first starts and keeps in its ledger, so a project made again never meets an old run's total.

## Commands

    airlock meter serve      run the meter (the installed service does this)
    airlock meter status     today's total, the limits, and each run's spend today and on all days
    airlock meter limit --daily 40
                             0 refuses every call; `none` (in any case) takes the limit off
    airlock meter install [--daily N|0|none] [--yes] [--from-worktree]
                             register it at the gateway and start it at login; prints what it will change and asks first
    airlock meter uninstall [--yes]
                             the reverse; keeps the gateway's config as it found it in
                             gateway.toml.before-uninstall-<date and time>, and keeps the meter's books

A lane uses it with `budgets: {..., cap: meter}`. `airlock check` says which lanes do.

## What it costs to rely on

The gateway will not start while a registered meter is unreachable, and the gateway starts at login. The installed meter is a login service that restarts if it dies. If you ever find the gateway down after an upgrade or a crash, start the meter (`airlock meter serve`) and the gateway comes up within seconds; or take the registration out with `airlock meter uninstall`. `airlock meter status` and both plans say when the installed service's interpreter is gone, or cannot load the meter (a checkout switched to a commit without it, an environment without `grpcio`).

No real run may be in flight during an uninstall, a reinstall, or a session of the `-m meter` tests. An uninstall or a reinstall leaves the gateway without the meter, or with a new one, for a few seconds; a `-m meter` session stops the installed meter and puts a test meter in its place, with empty books, no daily limit and a clock the tests move, and whatever a real run spends meanwhile never reaches the real books. An uninstall does not look for live runs first; look with `airlock list`. The meter's real-sandbox tests refuse to start while any `airlock-` sandbox has a live owner, so a real run is never metered by the test meter.

If `meter.db` is damaged, every call of every metered run is refused `meter_fault`, and restarting the meter does not help. To start again, with no metered run live: `launchctl bootout gui/$(id -u)/dev.airlock.meter`; move `~/.local/state/airlock/meter.db` aside (and `meter.db-journal` beside it, if there is one), say to `meter.db.damaged`; then `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/dev.airlock.meter.plist`. A new, empty `meter.db` is made. What that costs: every run's total, and so every hard cap, starts again from nothing, and so does today's total against the daily limit. A run resumed afterwards may spend up to its whole `hard_usd` again; the engine's own count from its ledger still stops it at `ticket_usd`. Until the day turns, lower the daily limit by what the meter had booked today, if you know it (`airlock meter status` from before, or `sqlite3 meter.db.damaged .recover` may give back some rows).

## Installing it, and undoing it by hand

Install from the checkout you keep. The login service runs that checkout's Python and source; if the checkout is moved or removed the meter cannot start, and then the gateway cannot start either. `install` refuses to run from a linked git worktree (it says so, and `--from-worktree` overrides it, with a warning in the plan). After moving or removing a checkout, run `airlock meter uninstall` first, or install again from the new place; `airlock meter status` and the uninstall plan say when the installed service's program is no longer there.

`airlock meter install` prints this, and asks, before it does any of it:

- writes `~/Library/LaunchAgents/dev.airlock.meter.plist`, a login service that runs `airlock meter serve --state ~/.local/state/airlock` and restarts it if it dies; its logs are `~/.local/state/airlock/meter.out.log` and `meter.err.log`;
- stops an older copy of the service, if there is one, and waits until `launchctl print` no longer knows it and nothing listens on ports 50651 and 50652; then runs `launchctl bootstrap` and `launchctl print` on it, and waits for the meter to answer;
- with `--daily`, writes the limit to `~/.local/state/airlock/meter.json` (`meter.db`, the books, is created there when the meter starts);
- copies `/opt/homebrew/var/openshell/gateway.toml` to `gateway.toml.before-airlock-meter` beside it, then adds a blank line and an 8-line block (between `# airlock-meter begin` and `# airlock-meter end`) to it;
- runs `brew services restart openshell` and waits for `openshell status` to answer. This takes a few seconds; sandboxes running at the time would be interrupted.

If any step fails, what was changed is put back and what could not be is listed with the command to do it. An install over a working install changes only what differs. `airlock meter uninstall` reverses it in this order: copy the config to `gateway.toml.before-uninstall-<date and time>`, take the block out, restart the gateway and see it answer, and only then stop the service and delete the plist. The books are kept.

To undo by hand, in this order: take the lines from `# airlock-meter begin` to `# airlock-meter end` out of `/opt/homebrew/var/openshell/gateway.toml` (or copy `gateway.toml.before-airlock-meter` back over it, if nothing else in it has changed since); `brew services restart openshell`; then `launchctl bootout gui/$(id -u)/dev.airlock.meter` and `rm ~/Library/LaunchAgents/dev.airlock.meter.plist`.
