# Better Stack errors and analytics

Telemetry is **off by default**. Hardware features work without credentials, network access,
or the optional error SDK. Operators enable reporting explicitly; installation never opts users in.

## Configure

The project has independent EU destinations:

- [Errors](https://errors.betterstack.com/team/t657889/applications/3006554/data-ingestion)
- Logs source `3006553`, `asus-zenbook-linux-tools`
- [Helper diagnostics dashboard](https://telemetry.betterstack.com/team/t657889/dashboards/1259635)

Install your distribution's `python3-sentry-sdk` package (Arch: `python-sentry-sdk`)
for error reporting. Logs need only Python's standard library. The Poetry environment includes
`sentry-sdk` for development and container deployments. On distributions without the package,
use a dedicated virtual environment and set the service's `ExecStart` to that environment's Python
plus the existing daemon path. Never install packages into the system Python with `--break-system-packages`.

Create `/etc/asus-zenbook-linux-tools/telemetry.env`, owned by root with mode `0600`:

```ini
ASUS_TELEMETRY_ENABLED=1
ASUS_BETTER_STACK_ENDPOINT=https://s3006553.eu-central-1a.betterstackdata.com
ASUS_BETTER_STACK_TOKEN=YOUR_LOGS_SOURCE_TOKEN
ASUS_BETTER_STACK_DSN=YOUR_ERRORS_DSN
```

Use the source's ingest token and application's DSN from Better Stack. A team management API token
must never appear here or ship in a package. Either destination can be configured independently.
Only HTTPS Better Stack ingestion hosts are accepted. Redirects are not followed.

After saving, restart the configured services:

```bash
sudo systemctl restart asus-hotkey-daemon.service asus-touchpad-share.service
```

Only restart services you installed. To opt out, set `ASUS_TELEMETRY_ENABLED=0` and restart them.
Remove the configuration file to erase credentials. Uninstallation does not delete operator secrets.

## Data contract

Errors capture daemon failures, nonzero `SystemExit`, uncaught worker exceptions, and product warnings.
The original exception class, numeric OS errno and source frame locations remain available.
Exception text, locals, source snippets, arbitrary logger arguments, absolute paths and host context
are excluded. The isolated SDK client disables automatic integrations to avoid duplicate capture;
the daemon wrapper owns the logging and thread hooks and restores them on exit.

Analytics use a separate Logs destination. Successful startup and helper completion never create Errors issues.

| Event | Fields | Meaning |
| --- | --- | --- |
| `app.started` | component, release | A reporting-enabled daemon started |
| `app.stopped` | component, release | The daemon reached cleanup, including failure cleanup |
| `helper.completed` | feature, outcome, duration_ms | A helper finished, timed out or could not execute |
| `runtime.warning` | component, release, outcome | A product warning occurred |

Every log has `schema_version=1` and an event timestamp. Durations remain numeric milliseconds.
Feature names and outcomes come from fixed catalogs. Completion success means the helper returned zero;
it does not prove a desktop action was visible. No keystrokes, pointer coordinates, screenshot content,
window titles, usernames, machine IDs, IP fields, user files or command arguments are collected.
The remote service necessarily sees the connection's network address.

The initial coverage is the hotkey and touchpad daemons and helpers launched through them.
Standalone shell invocations, installer failures, sound boot hooks and hard process kills are not captured.
A stopped or offline laptop is not an outage signal. Do not configure missing-heartbeat alerts for user laptops.

## Reliability and limits

Each daemon allows 60 events per minute and three repeated error reports per stage/class per minute.
This bounds process traffic, not account spending or cross-process restart storms; set account budgets separately.
Logs use a 128-record memory queue, a two-second network timeout and at most three delivery attempts.
Only 429, server failures and network errors retry. Authentication failures, quota responses and redirects do not.
Overload drops records without blocking the hardware event loop. There is no disk spool or delivery guarantee.
Each destination has a two-second shutdown flush budget. Failed delivery produces a local diagnostic;
Logs counters distinguish delivered, failed and dropped events. Logs and Errors can fail independently.

## Verify and investigate

Verify a controlled exception in Errors and a synthetic log in Logs independently before relying on reporting.
Use component `verification` for probes and exclude it from production analysis. Resolve only the synthetic issue
when verification finishes. Never treat HTTP acceptance alone as proof that an event is queryable.
Check `journalctl -u asus-hotkey-daemon -u asus-touchpad-share` for configuration or delivery diagnostics.

For analytics, group helper outcomes and numeric durations by release, component and feature.
Use completed helpers as the denominator for helper failure rate; lifecycle events are not helper attempts.
Metrics extracted from logs are required for persistent Better Stack dashboards. Verify extraction and queries
before creating charts. Missing data is unknown, not zero failures. These are bounded observations, not exact
user counts, install counts or unbiased feature-use totals.

Before every release, check both Errors and Logs, record the time range and release filter, investigate new
production failures, and distinguish code tests from live delivery verification. Do not resolve real issues
merely because a patch exists or a verification event succeeded.

## Lessons reused

RoRadio separates its client DSN, service Logs token and release management token, uses bounded failure
reporting, and verifies transport independently from symbols and dashboards. Whisper Pro ASR's
[PR 85](https://github.com/ventura8/Whisper-Pro-ASR/pull/85) separates successful analytics from Errors,
preserves numeric timings and safe failure context, scrubs sensitive data, and bounds SDK shutdown.
Both project agents were consulted for this integration. Their unverified deployment gaps are not treated
as proof that our own delivery or dashboards work.

## Initial live verification

On 21 December 2026, the v1.0.13 candidate sent three synthetic Logs events and one controlled exception.
Both destinations returned queryable records. Extracted metrics preserved helper durations of 12.5 and 25 milliseconds,
counted two completions without double-counting metric rows, and produced the expected synthetic failure ratio of 0.5.
The three dashboard queries were executed successfully before their charts were created.
The synthetic error was resolved after verification. This is ingestion proof, not production hardware validation.
