# Design note: closing the feasible monitoring gaps (read-only, no code)

Hard constraints: read-only, no new agents, no AI, no dependency on Sentinel/Hub for the basic checks.
Each item says what would be read, what can still not be known, and the failure mode.

## (a) WebSocket probe
- Read-only handshake only: open `wss://` or `ws://`, require HTTP 101 and a valid `Sec-WebSocket-Accept`,
  then close (close frame) without sending application data. Timeout bound by the check timeout; no payload.
- Cannot know: whether the application protocol behind the socket works. State it as "handshake OK".
- Failure mode: any error -> CRITICAL by the existing service policy, timeout -> UNKNOWN. TLS verified.
- Needs a small stdlib/httpx-based probe and a new check type in `[[services]]`; no new dependency preferred.

## (b) systemd timers and cron
- Direct reads need execution on the host, which BMS must not do. Feasible alternative: read via the Sentinel
  read-only scope `host_read` of the timer state file (`systemctl list-timers` cannot be run by BMS). That
  requires a dedicated read scope for specific files and the Hub being up; it makes the check depend on Sentinel.
  Recommendation: do NOT put it in the basic-checks path. Make it an optional source whose loss shows UNKNOWN
  for those automations only, as today. Cron is judged by its observable outputs (a heartbeat file mtime or a
  backup task) rather than by reading crontabs.
- Cannot know: that a job body succeeded unless it writes a verifiable result.

## (c) vzdump runs without a schedule
Already listed as a gap: runs seen in task history that do not match a Proxmox plan or a configured
`external_vzdump`. Closing it means declaring each such run source in config (`external_vzdump`) or removing
the manual run. No code is needed beyond documentation; the gap stays an informational line by design.

## Order of value
1. WebSocket probe (self-contained, direct). 2. Declare external vzdump sources (config only).
3. Timers/cron via Sentinel only with a separate scope and review.
