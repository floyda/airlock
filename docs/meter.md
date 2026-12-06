# The spend meter

Optional. Without it, airlock still enforces each ticket's budget from its own count of what a worker's stream reports. What that count cannot see is a second program in the sandbox that calls the model and says nothing. The meter can: it sits at the OpenShell gateway, outside every sandbox, and sees every call.

What a worker or a build can and cannot do, with the meter and without it, is set out row by row in `docs/interfaces.md` ("What a worker, or a build, cannot do").

## What it does

- Counts the tokens and web searches of every reply from the model API, by sandbox, and adds up dollars by run and by day; a search is a cent. The figures are kept in `~/.local/state/airlock/meter.db` and survive a restart. A reply whose counts cannot be read is cut off where that shows (`reply_not_countable`): a streamed reply has partly reached the worker by then, and the rest is withheld. What could be read is booked, and the run is stopped: the API has billed that reply, so what the run has spent is no longer known, and every later call of the run is refused `reply_not_countable` for as long as the meter runs. An error reply from the API (a 429 or a 529, say) is not billed and stops nothing.
- Refuses a sandbox's calls once its ticket reaches the lane's `hard_usd` (reason `spend_cap_exceeded`), and every sandbox's calls once the day's total reaches the daily limit (`daily_cap_exceeded`).
- Refuses a sandbox the engine has not named, or has not been heard from about for two minutes (`unknown_sandbox`, `heartbeat_stale`). A worker whose engine has died cannot go on spending.
- Refuses a call to the model that declares a remote MCP server, or a server-side tool other than web search, or names a model with no price (`mcp_server_refused`, `server_tool_refused`, `model_unpriced`). The body of a call to the model is held and checked before anything of the call goes on: the gateway opens no connection to the model's host for a call refused on its body. Web search is allowed only for a lane that has it on (`web_search`, on by default), which the lane's worker policy tells the meter; web fetch, code execution and MCP toolsets never are.
- Fails closed. If the meter is down, the gateway blocks every model call from a metered sandbox, and nothing is spent. If a reply's cost cannot be written to its books, that run's calls are refused (`meter_fault`) until it has been. Both stops, this one and `reply_not_countable`'s, are held in the meter's memory: restarting the meter lifts them (`launchctl kickstart -k gui/$(id -u)/dev.airlock.meter` for the installed service; for one run by hand, stop it and run `airlock meter serve` again). A `meter_fault` stop also lifts once what the run owes can be written, which `airlock meter status` tries each time it is asked. `airlock meter status` prints `stopped:` and the code beside each run the meter has stopped, and the meter's log (`~/.local/state/airlock/meter.err.log`) says why; the engine stops such a run as `meter_fault` with the same advice, and `airlock resume` refuses it while the meter still holds it.

It never sees a credential: the gateway adds those after the meter has been asked. It listens on this machine's loopback address only, with no authentication: anything running as you on this machine can talk to it.

## The limits

| Limit | Set in | Covers |
|---|---|---|
| `hard_usd` | a lane's `budgets` (default: one and a half times `ticket_usd`) | one ticket, across all its rounds and sandboxes |
| daily | `airlock meter limit --daily N` | everything the meter sees in a calendar day, across all lanes and credentials |

The engine stops a ticket in an orderly way at `ticket_usd`; the meter is the wall behind it. Neither meter limit is exact: a limit is checked when a call arrives and its cost booked when the reply ends, so a run can pass `hard_usd`, and a day the daily limit, by at most the cost of the calls already in flight when it is reached. A worker that runs several calls at once (subagents, say) can have several in flight, each up to its `max_tokens` of output. The day turns at local midnight. A run the daily limit stops is stopped, not failed: `airlock resume RUN` carries it on the next day, or at once after `airlock meter limit --daily` raises the limit. `airlock meter status` prints today's total, the daily limit, and each run's total and hard cap, and whether the meter has stopped it. A run is named to the meter by a key the engine makes when the run first starts and keeps in its ledger, so a project made again never meets an old run's total.

## Commands

    airlock meter serve      run the meter (the installed service does this)
    airlock meter status     today's total and the limits
    airlock meter limit --daily 40
    airlock meter install [--daily N|none] [--yes] [--from-worktree]
                             register it at the gateway and start it at login; prints what it will change and asks first
    airlock meter uninstall [--yes]
                             the reverse; keeps the gateway's config as it found it in
                             gateway.toml.before-uninstall-<date and time>, and keeps the meter's books

A lane uses it with `budgets: {..., cap: meter}`. `airlock check` says which lanes do.

## What it costs to rely on

The gateway will not start while a registered meter is unreachable, and the gateway starts at login. The installed meter is a login service that restarts if it dies. If you ever find the gateway down after an upgrade or a crash, start the meter (`airlock meter serve`) and the gateway comes up within seconds; or take the registration out with `airlock meter uninstall`.

## Installing it, and undoing it by hand

Install from the checkout you keep. The login service runs that checkout's Python and source; if the checkout is moved or removed the meter cannot start, and then the gateway cannot start either. `install` refuses to run from a linked git worktree (it says so, and `--from-worktree` overrides it, with a warning in the plan). After moving or removing a checkout, run `airlock meter uninstall` first, or install again from the new place; `airlock meter status` and the uninstall plan say when the installed service's program is no longer there.

`airlock meter install` prints this, and asks, before it does any of it:

- writes `~/Library/LaunchAgents/dev.airlock.meter.plist`, a login service that runs `airlock meter serve --state ~/.local/state/airlock` and restarts it if it dies; its logs are `~/.local/state/airlock/meter.out.log` and `meter.err.log`;
- runs `launchctl bootstrap` and `launchctl print` on it, and waits for the meter to answer;
- with `--daily`, writes the limit to `~/.local/state/airlock/meter.json` (`meter.db`, the books, is created there when the meter starts);
- copies `/opt/homebrew/var/openshell/gateway.toml` to `gateway.toml.before-airlock-meter` beside it, then adds a blank line and an 8-line block (between `# airlock-meter begin` and `# airlock-meter end`) to it;
- runs `brew services restart openshell` and waits for `openshell status` to answer. This takes a few seconds; sandboxes running at the time would be interrupted.

If any step fails, what was changed is put back and what could not be is listed with the command to do it. An install over a working install changes only what differs. `airlock meter uninstall` reverses it in this order: copy the config to `gateway.toml.before-uninstall-<date and time>`, take the block out, restart the gateway and see it answer, and only then stop the service and delete the plist. The books are kept.

To undo by hand, in this order: take the lines from `# airlock-meter begin` to `# airlock-meter end` out of `/opt/homebrew/var/openshell/gateway.toml` (or copy `gateway.toml.before-airlock-meter` back over it, if nothing else in it has changed since); `brew services restart openshell`; then `launchctl bootout gui/$(id -u)/dev.airlock.meter` and `rm ~/Library/LaunchAgents/dev.airlock.meter.plist`.
