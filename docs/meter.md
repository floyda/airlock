# The spend meter

Optional. Without it, airlock still enforces each ticket's budget from its own count of what a worker's stream reports. What that count cannot see is a second program in the sandbox that calls the model and says nothing. The meter can: it sits at the OpenShell gateway, outside every sandbox, and sees every call.

## What it does

- Counts the tokens and web searches of every reply from the model API, by sandbox, and adds up dollars by run and by day; a search is a cent. The figures are kept in `~/.local/state/airlock/meter.db` and survive a restart. A reply whose counts cannot be read is not delivered (`reply_not_countable`).
- Refuses a sandbox's calls once its ticket reaches the lane's `hard_usd` (reason `spend_cap_exceeded`), and every sandbox's calls once the day's total reaches the daily limit (`daily_cap_exceeded`).
- Refuses a sandbox the engine has not named, or has not been heard from about for two minutes (`unknown_sandbox`, `heartbeat_stale`). A worker whose engine has died cannot go on spending.
- Refuses a call to the model that declares a remote MCP server, or a server-side tool other than web search, or names a model with no price (`mcp_server_refused`, `server_tool_refused`, `model_unpriced`). Web search is allowed only for a lane that has it on (`web_search`, on by default), which the lane's worker policy tells the meter; web fetch, code execution and MCP toolsets never are.
- Fails closed. If the meter is down, the gateway blocks every model call from a metered sandbox, and nothing is spent. If a reply's cost cannot be written to its books, that run's calls are refused (`meter_fault`) until it has been.

It never sees a credential: the gateway adds those after the meter has been asked. It listens on this machine's loopback address only, with no authentication: anything running as you on this machine can talk to it.

## The limits

| Limit | Set in | Covers |
|---|---|---|
| `hard_usd` | a lane's `budgets` (default: one and a half times `ticket_usd`) | one ticket, across all its rounds and sandboxes |
| daily | `airlock meter limit --daily N` | everything the meter sees in a calendar day, across all lanes and credentials |

The engine stops a ticket in an orderly way at `ticket_usd`; the meter is the wall behind it. The day turns at local midnight. A run the daily limit stops is stopped, not failed: `airlock resume RUN` carries it on the next day, or at once after `airlock meter limit --daily` raises the limit. `airlock meter status` prints today's total, the daily limit, and each run's total and hard cap.

## Commands

    airlock meter serve      run the meter (the installed service does this)
    airlock meter status     today's total and the limits
    airlock meter limit --daily 40
    airlock meter install    register it at the gateway and start it at login; asks first
    airlock meter uninstall  the reverse

A lane uses it with `budgets: {..., cap: meter}`. `airlock check` says which lanes do.

## What it costs to rely on

The gateway will not start while a registered meter is unreachable, and the gateway starts at login. The installed meter is a login service that restarts if it dies. If you ever find the gateway down after an upgrade or a crash, start the meter (`airlock meter serve`) and the gateway comes up within seconds; or take the registration out with `airlock meter uninstall`.
