# Better Stack errors and analytics

Errors and coarse analytics are **on by default**, with `ASUS_TELEMETRY_ENABLED=0` as an explicit opt-out.
The app includes its public client DSN; no account setup or private Logs token is needed.
Hardware features continue to work offline. Reporting uses bounded background delivery.

## Configure

The project uses EU ingestion:

- [Errors](https://errors.betterstack.com/team/t657889/applications/3006554/data-ingestion)
- Default analytics: the same application's Logs collection (`3006554`), separate from its Errors issues
- Optional HTTP Logs source `3006553`, `asus-zenbook-linux-tools`, for operator-configured destinations
- [Helper diagnostics dashboard](https://telemetry.betterstack.com/team/t657889/dashboards/1259635)

Errors use an isolated Sentry SDK when installed, with a standard-library fallback when it is absent.
Analytics use Python's standard library. Neither channel requires installing an SDK manually.
The public DSN permits submissions only, not reading events or managing the account.
[Sentry documents public client DSNs](https://docs.sentry.io/concepts/key-terms/dsn-explainer/);
[Better Stack supports them in client SDKs](https://betterstack.com/docs/errors/collecting-errors/sentry-sdk/).
Third parties can submit events with a public DSN; account budgets and abuse controls remain necessary.

### Opt out

Create `/etc/asus-zenbook-linux-tools/telemetry.env`, owned by root with mode `0600`, containing:

```ini
ASUS_TELEMETRY_ENABLED=0
```

Restart the installed services after changing the file. The installer preserves it across upgrades and reinstallations.

### Optional destination overrides

Create `/etc/asus-zenbook-linux-tools/telemetry.env`, owned by root with mode `0600`:

```ini
ASUS_BETTER_STACK_ENDPOINT=https://s3006553.eu-central-1a.betterstackdata.com
ASUS_BETTER_STACK_TOKEN=YOUR_LOGS_SOURCE_TOKEN
ASUS_BETTER_STACK_DSN=YOUR_ERRORS_DSN
```

Use your source's ingest token and application's DSN from Better Stack. Private Logs tokens and team management API tokens
must never ship in a package. A management token must never appear in runtime configuration either.
Either channel can be configured independently. Explicitly empty endpoint/token overrides disable Logs;
an empty DSN disables Errors and default DSN Logs. Malformed or incomplete overrides fail locally without restoring defaults.
Only HTTPS Better Stack ingestion hosts are accepted. Redirects are not followed.

After saving, restart the configured services:

```bash
sudo systemctl restart asus-hotkey-daemon.service asus-touchpad-share.service asus-settings.service
```

Only restart services you installed. To opt out, set `ASUS_TELEMETRY_ENABLED=0` and restart them.
The opt-out is checked before creating either client. Keep the file to preserve your choice across
upgrades and reinstallations; uninstallation does not delete operator configuration. Removing the
file restores default reporting. Tests explicitly disable reporting.

## Data contract

Errors capture daemon failures, nonzero `SystemExit`, uncaught worker exceptions, and product warnings.
The original exception class, numeric OS errno and source frame locations remain available.
Exception text, locals, source snippets, arbitrary logger arguments, absolute paths and host context
are excluded. The isolated SDK client disables automatic integrations to avoid duplicate capture;
the daemon wrapper owns the logging and thread hooks and restores them on exit.

Analytics use structured `log` envelopes. Successful startup and helper completion never create Errors issues.

| Event | Fields | Meaning |
| --- | --- | --- |
| `app.started` | component, release | A reporting-enabled daemon started |
| `app.stopped` | component, release | The daemon reached cleanup, including failure cleanup |
| `helper.completed` | feature, outcome, duration_ms | A helper finished, timed out or could not execute |
| `runtime.warning` | component, release, outcome | A product warning occurred |

Every event and error also carries `installation_id`, a random UUID created on the first report and stored in
`/var/lib/asus-zenbook-linux-tools/installation-id`. It groups the reports of one installation, so a fix can be confirmed
across releases. It is not derived from hardware, host name, machine ID or user. Delete the file and restart the services
to get a new one. Opting out creates no ID; purging the package or uninstalling removes it with the state directory.

Every log has `schema_version=1` and an event timestamp. Durations remain numeric milliseconds.
Feature names and outcomes come from fixed catalogs. Completion success means the helper returned zero;
it does not prove a desktop action was visible. No keystrokes, pointer coordinates, screenshot content,
window titles, usernames, hardware or machine IDs, chosen settings, temperatures, fan curves,
IP fields, user files or command arguments are collected.
The remote service necessarily sees the connection's network address. The project application's ingestion transformations
remove backend-added user/IP context from stored events; custom destinations need equivalent operator configuration.

Coverage is the hotkey, touchpad and settings services and helpers launched through them. The settings service reports
the changed feature (such as `fan-mode`), its outcome and duration, not the value. The settings window sends nothing itself.
Services handle `SIGTERM`, so a normal stop or restart sends `app.stopped` and flushes queued events.
Standalone shell invocations, installer failures, sound boot hooks and hard process kills are not captured.
A stopped or offline laptop is not an outage signal. Do not configure missing-heartbeat alerts for user laptops.

## Reliability and limits

Each daemon allows 60 events per minute and three repeated error reports per stage/class per minute.
This bounds process traffic, not account spending or cross-process restart storms; set account budgets separately.
Logs use a 128-record memory queue, a two-second network timeout and at most three attempts to deliver to a reachable server.
While no connection is possible, for example before Wi-Fi connects after boot, an event is retried for about five minutes.
Errors sent through the optional Sentry SDK do not wait like this: an error raised before the network is up can be lost.
Only 429, server failures and network errors retry. Authentication failures, quota responses and redirects do not.
Overload drops records without blocking the hardware event loop. There is no disk spool or delivery guarantee.
Each destination has a two-second shutdown flush budget. Failed delivery produces a local diagnostic;
Worker counters distinguish delivered, failed and dropped events. Logs and Errors can fail independently.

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

The dashboard's default-reporting section shows received Logs, production exceptions and synthetic error verification.
Default analytics fields are stored under `raw.attributes` in application `3006554`; they are not extracted labels
in its application metrics schema. Analyze detailed helper outcomes and durations using raw Logs queries.
The original helper charts use optional HTTP source `3006553` and only reflect installations configured for that source.

Before every release, check both Errors and Logs, record the time range and release filter, investigate new
production failures, and distinguish code tests from live delivery verification. Do not resolve real issues
merely because a patch exists or a verification event succeeded.

## Lessons reused

RoRadio separates its client DSN, service Logs token and release management token, uses bounded failure
reporting, and verifies transport independently from symbols and dashboards. Whisper Pro ASR's
[PR 85](https://github.com/ventura8/Whisper-Pro-ASR/pull/85) separates successful analytics from Errors,
preserves numeric timings and safe failure context, scrubs sensitive data, and bounds SDK shutdown.
Geekbench's public-DSN structured Logs implementation was independently verified for ASUS and reused to avoid
shipping a private Logs token or operating a relay. Eight local projects received the verified protocol and field mapping.
RoRadio and Whisper agents were consulted earlier; their remote host was unavailable for the latest follow-up.
Their unverified deployment gaps are not treated
as proof that our own delivery or dashboards work.

## Initial live verification

On 21 December 2026, the v1.0.13 candidate sent three synthetic Logs events and one controlled exception.
Both destinations returned queryable records. Extracted metrics preserved helper durations of 12.5 and 25 milliseconds,
counted two completions without double-counting metric rows, and produced the expected synthetic failure ratio of 0.5.
The three dashboard queries were executed successfully before their charts were created.
The synthetic error was resolved after verification. This is ingestion proof, not production hardware validation.

Default public-DSN delivery was then verified independently: structured Logs preserve `12.5` and `25.0` millisecond
durations, and both SDK and standard-library error transports produce queryable exceptions. Explicit event environment
tagging keeps probes in `verification`; ingestion transformations remove backend-added user context without changing grouping.
The dashboard excludes the one earlier synthetic production-labeled error before 21:00 UTC on 21 December 2026.
Its default-reporting charts use application `3006554`; detailed helper charts remain labeled as HTTP overrides.
