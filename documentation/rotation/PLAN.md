# Secret expiry, validity checks and rotation

**Status** Phase 1 implements local `track` and `expiry` commands and optional
Slack counts. See the [command reference](../../docs/commands.md) for usage.
Provider checks and rotation remain proposals.

**Start with the offline expiry report.** An operator should be able to answer
"Which production credentials need attention this month, and who owns them?"
without reading any secret values or contacting a provider. Ship that before
adding network access or permission to change a credential.

The motivating case is [CI Monitor MR !28](https://gitlab.com/norsktest/cimonitor/-/merge_requests/28).
Missing pipeline results raised a question about an existing GitLab token.
Its expiry was never confirmed. The new Datadog key raises a different question
because the team chooses when to replace it. Both credentials reach the
application through Vercel.

## What we need to know

| Question | Source of truth | Example |
| --- | --- | --- |
| When does it stop working? | Issuer deadline or an explicitly recorded date | GitLab group token expires at midnight UTC |
| When should we replace it? | Local policy and the last confirmed issue or rotation date | Rotate a Datadog key every 90 days |
| Does it work today? | A recent check using the credential | The key is valid but cannot read one project's pipelines |
| Has everyone switched? | A fresh observation from each running consumer | A new production deployment successfully sent metrics |

Keep these answers separate. A credential may be revoked early, an unexpired
token may lack access, and an old deployment may still hold the previous key.
Never infer issue time or expiry from the name, token prefix, file time or
`secrets.updated_at`. That field is advisory merge metadata and may come
from the sender of an import.

## 1. Track deadlines locally and report them

### First pull request

- [x] Add a pure deadline calculator in `seeqret/lifecycle/deadlines.py` with an
  injected UTC clock. Cover the boundary cases below before wiring up SQLite.
- [x] Add the migration and metadata-only storage methods described below.
  Register the commands from `seeqret/cli_group_lifecycle.py` in
  [main.py](../../seeqret/main.py).
- [x] Implement `track` for one existing, fully qualified reference and
  `expiry` for a [filter](../../docs/filter-strings.md). Reuse `FilterSpec`
  for reads. Reject empty components, patterns, lists and ambiguous matches
  on writes. Use exact SQL equality for mutations.
- [x] Add CLI examples to [the command reference](../../docs/commands.md)
  and record the schema change in [CHANGES.md](../../CHANGES.md). Keep the
  behavior of `seeqret.get()`, `get`, `list` and `env` unchanged.

Example setup for two existing vault entries, using illustrative dates and IDs.
These examples contain no credential values.

```powershell
seeqret track cimonitor:prod:GITLAB_PAT --provider gitlab-group --resource norsktest `
    --token-id 12345 --expires 2027-01-12 --rotate-before 30d --owner bjorn

seeqret track cimonitor:prod:DD_API_KEY --provider datadog-eu --no-expiry `
    --issued-at 2026-09-01 --rotate-every 90d --owner bjorn

seeqret expiry 'cimonitor:prod:*'
seeqret expiry --within 30d --json --strict
```

Example default report on 2026-12-31 UTC

```text
SECRET                       EXPIRES       ROTATE BY    CHECK       OWNER
cimonitor:prod:DD_API_KEY    never         2026-11-30   unchecked   bjorn
cimonitor:prod:GITLAB_PAT    2027-01-12    2026-12-13   unchecked   bjorn
cimonitor:prod:CRON_SECRET   unknown       unknown      unchecked   -
```

- Persist instants as UTC ISO 8601 text. A date alone means 00:00 UTC.
  Reject ambiguous timestamps and invalid durations. At the exact expiry
  instant a credential is expired.
- Use the earliest available deadline from `expires_at - rotate_before`
  and `(rotated_at or issued_at) + rotate_every`. Without a lead time,
  the expiry itself is a deadline. A missing interval baseline is a
  reportable gap. A provider without expiry can still have a rotation date.
- Distinguish `unknown` from an explicit `never`. Permit a manual provider
  for application-owned credentials such as `CRON_SECRET`. Record the source
  of each expiry observation. Allow corrections without altering the value.
- Show all selected entries by default. With `--within Nd`, include expired,
  overdue and upcoming deadlines through the inclusive cutoff. Count unknown
  deadlines separately so a filtered report cannot imply full coverage.
  Sort by next action date, then reference. Supply stable JSON fields for
  dates, reason codes, check time, owner and summary counts.
- Default to exit 0 on a completed report. With `--strict`, return 1 for
  expired, due, upcoming within the requested window, invalid or incomplete
  tracked entries. Untracked entries count toward coverage only. Reserve 2
  for usage errors and 3 for an incomplete run such as an unreadable vault.
  Keep diagnostics on stderr and JSON alone on stdout.

### Storage and compatibility

Python and [jseeqret](https://github.com/thebjorn/jseeqret) share SQLite.
Python uses migration 008 after the shared version 007. The JavaScript
client at `6821217` reads and writes the upgraded vault. Its
[expiry plan](https://github.com/thebjorn/jseeqret/blob/master/documentation/auto-rotation/plan.md)
and [rotation plan](https://github.com/thebjorn/jseeqret/blob/master/documentation/rotation/plan.md)
remain proposals. A JS migration must mirror
[008](../../seeqret/migrations/db_v_008.py), including the triggers and UTC
encoding. A null deadline starts as unknown. Ordinary edits invalidate
observations and never establish a provider rotation date.

1. Register [migration 008](../../seeqret/migrations/db_v_008.py) in
   [initialize_database.py](../../seeqret/migrations/initialize_database.py).
   Add nullable `expires_at` and `rotated_at` text columns to `secrets`.
   Keep migration idempotent. Existing vaults start untracked. Keep legacy
   reads working and direct lifecycle writes to `seeqret upgrade` if needed.
2. Add a local `secret_lifecycle` row per tracked secret, keyed by
   `secrets.id`. Separate policy (owner, provider, resource, intervals)
   from observations (credential ID, issue time, expiry kind and source,
   last check result and time). Use a fresh revision on replacement to
   reject stale results. Keep provider configuration and consumer bindings
   encrypted with the vault's existing helpers. Store management credential
   references only. Add provider checks and consumer fields as those phases ship.
3. In [SqliteStorage](../../seeqret/storage/sqlite_storage.py), select only
   the identifying fields and metadata for reports. Avoid fetching `value`
   or formatting a [Secret](../../seeqret/models/secret.py), whose string
   methods expose plaintext. Metadata edits must leave `updated_at` alone.
4. Invalidate credential-specific dates, IDs, checks and permission to
   auto-rotate on value replacement. Retain owner and policy for review.
   Cover edit, forced add, importenv, load, Slack receive and SSH pull.
   Use SQLite triggers for changed ciphertext and deletion so older writers
   also invalidate observations. Remove associated rows on delete, including
   bulk removal. Test delete and recreate with the same name and reused ID.
   A conservative recheck after re-encryption is acceptable.
5. Keep lifecycle data local to the vault in v1. Normal exports, Slack
   transfers, backups intended for sharing and environment files carry
   only the current value and their existing fields. Imported data cannot
   register a network destination or authorize rotation. Add cross-client
   fixtures before changing any transfer format.

**Deletion safeguards.** [PR #31](https://github.com/thebjorn/seeqret/pull/31)
fixed `rm key` so it rejects blank filters, honors cancellation and omits
values from the preview. The [isolated vault tests](../../tests/test_cli_rm_key.py)
verify that cancellation preserves lifecycle metadata and confirmed
deletion removes it only for the matching secrets.

### Scheduled reporting

- [ ] Run the offline JSON report once a day from an existing scheduler
  with access to the intended vault. Avoid a new daemon. Give the scheduler
  a separate failure alert for missing runs, errors and stale checks.
- [ ] Keep [GitLab's expiry emails](https://docs.gitlab.com/user/group/settings/group_access_tokens/#access-token-expiration)
  as a fallback. Direct group Owners receive them 60, 30 and 7 days before
  expiry. The person responsible for a deployment may be someone else.
- [x] Start with a local report. Use `slack notify-expiry` for opt-in
  aggregate counts in an approved private channel. Notify on threshold crossings
  (suggested 30, 7 and 1 days), expiry and recovery. Deduplicate by vault,
  reference, revision, deadline and threshold. Advance the notification
  marker only after successful delivery. Limit external detail to what
  recipients need. Never attach a vault export.

**Done when** a fresh or upgraded test vault produces the expected table and
JSON with networking and secret decryption disabled. Test exact UTC boundaries,
leap days, missing baselines, simultaneous deadlines, filters, strict exit
codes, legacy rows, edits in the same second and imports with old timestamps.

## 2. Check credentials with the issuer

- [ ] Add `seeqret check 'cimonitor:prod:*' --json`. Only contact explicitly
  configured providers. Keep `expiry` offline. Use an interface such as
  `inspect` for issuer metadata and `validate` for the credential itself.
  Implement GitLab first, then Datadog EU. Return only structured fields.
- [ ] Validate against fixed HTTPS origins for the configured site. Disable
  redirects carrying authentication, set timeouts, bound concurrency and
  respect rate limits. Only retry safe reads. Discard results if the local
  revision changed during the request.
- [ ] Distinguish `valid`, `rejected`, `forbidden`, `unknown` and
  `unchecked`. Preserve the last successful observation alongside the
  latest attempt. A timeout, rate limit or inaccessible resource cannot
  prove expiration. A valid key can still have insufficient project access.
  Report conflicts between manual and issuer dates with provenance.
- [ ] Redact HTTP and subprocess errors at the boundary. Keep values,
  authorization headers, raw responses, command arguments containing
  credentials and token fragments out of logs, traces, reports and alerts.
  Test with synthetic canaries in success and failure responses.

| Credential | What to check | Rotation method |
| --- | --- | --- |
| [GitLab personal token](https://docs.gitlab.com/api/personal_access_tokens/) | `GET /api/v4/personal_access_tokens/self` returns ID, active status, scopes and expiry. | Self-rotation is possible with `self_rotate` or `api`. |
| [GitLab group token](https://docs.gitlab.com/api/group_access_tokens/) | Record the group and ID at issuance. Read `GET /api/v4/groups/:id/access_tokens/:token_id` with authorized management access. Separately query a known private project's pipelines with the runtime token. | A group Owner can issue a second Reporter token with `read_api`. Set expiry explicitly. |
| [Datadog EU API key](https://docs.datadoghq.com/account_management/api-app-keys/) | No built-in expiry. [Validate](https://docs.datadoghq.com/api/latest/authentication/validate-api-key/) using `GET https://api.datadoghq.eu/api/v1/validate`. Record the key ID for later management. | A separate identity can [create](https://docs.datadoghq.com/api/latest/key-management/create-an-api-key/) and [delete](https://docs.datadoghq.com/api/latest/key-management/delete-an-api-key/) keys with `api_keys_write` and `api_keys_delete`. Allow time for propagation. |
| Application-owned shared secret | Record the policy and check both ends of the integration. | Coordinate acceptance by the receiver and rollout to every sender. Start with manual handling. |

**GitLab caveat.** A `read_api` token cannot rotate itself. GitLab's rotate
endpoint invalidates the old token immediately and can default to a one-week
lifetime. Reusing a revoked token for rotation can revoke its successor.
Exclude self-rotation from the automated workflow below. For production,
issue a second independent token and keep management rights off the application.

**Done when** fake HTTP tests cover good credentials, revoked credentials,
insufficient scope, missing resources, 429, timeout, invalid responses and
a concurrent edit. A credential can be checked without permission to mint
or revoke one. A failed metadata lookup leaves the last known expiry intact.

## 3. Replace a credential without interrupting consumers

### Start with manual staging

- [ ] Use the next coordinated migration for nullable `pending_value`,
  `previous_value` and `rotation_state` on `secrets`. Encrypt staged and
  prior values like the current one. Keep at most one of each. Store
  per-version dates and provider IDs for rollback and retirement.
- [ ] Add `seeqret/lifecycle/rotation.py` and `seeqret/cli_group_rotate.py`.
  Implement the transitions below with short SQLite transactions, a unique
  active operation per reference, and a revision check before each commit.
  Guard in-flight rows from unrelated writes, imports and bulk deletes,
  including from older clients. Keep network calls outside transactions.
- [ ] Persist a local operation journal with operation ID, phase, expected
  revision, provider IDs, required destinations and per-destination progress.
  Store no plaintext credentials. Record intent before external changes,
  then record their outcome. On restart reconcile with the provider before
  retrying an uncertain create, deploy or revoke. If issuance succeeded
  but the new value was lost, identify and retire the orphan before retrying.

| Proposed command | Effect |
| --- | --- |
| `rotate stage REF` | Read a replacement via hidden prompt or stdin. Save it as pending. Normal reads still return the original. |
| `rotate promote REF` | Validate the pending credential and its required scope. Atomically move current to previous and pending to current, update timestamps and record the new ID. |
| `rotate deploy REF` | Update each registered consumer, restart or redeploy it and record proof of adoption. Resume incomplete destinations only. |
| `rotate status` | Show operation age, state, remaining consumers and the next safe action. Flag stale previous credentials. |
| `rotate retire REF` | Require every consumer to be verified and operator confirmation. Revoke the exact previous ID at the issuer, confirm the outcome, then clear previous material. |
| `rotate rollback REF` | Before promotion, revoke or account for the candidate and discard it. After promotion, verify the old key still works, restore it and its metadata, roll back changed consumers, verify, then revoke the replacement. |

In a partial deployment keep both credentials usable and stop retirement.
If the old credential is already revoked, recover forward with a valid
replacement. If the provider cannot be queried, leave retirement pending
for explicit confirmation. Clearing a local field alone never proves revocation.

### Deliver and verify

- [ ] Define explicit consumer bindings. For Vercel record team, project ID,
  environment, variable name, optional branch and a verification method.
  Refuse an unexpected linked project or a variable shared across unintended
  targets. Keep production isolated from Preview and Development.
- [ ] Add `rotate bind REF` for local registration and include the bindings
  in `rotate status`. Snapshot the destination list on staging. Block changes
  to the list mid-rotation so a missing acknowledgement cannot be bypassed.
- [ ] Factor a safe adapter out of [cli_group_push.py](../../seeqret/cli_group_push.py).
  Its current remove-then-add sequence can leave a variable missing. Use
  [in-place updates](https://vercel.com/docs/cli/env) for existing variables,
  add only when absent and pass the value through stdin. Keep Secret visibility.
  [Deploy again](https://vercel.com/docs/environment-variables/managing-environment-variables)
  and wait for the new deployment to serve production.
- [ ] Verify the running application. [verify vercel](../../seeqret/cli_group_verify.py)
  compares pulled configuration. Vercel [Secret values are write-only](https://vercel.com/docs/environment-variables/sensitive-environment-variables).
  Use a fresh authenticated operation from the intended deployment. For
  [SSH remotes](../../seeqret/cli_remote_ssh.py), allow only stdin-based
  delivery for automation and specify a reload and independent health check.
- [ ] Keep the provider management identity in a restricted runner. Require
  an explicit consumer inventory and authority to retire the old ID.
  A key shared with an unknown consumer requires manual review.

### Automate only after rehearsing rollback

- [ ] Add `seeqret rotate run REF --dry-run` and
  `seeqret rotate run --due --dry-run`. Print the exact plan and missing
  prerequisites without decrypting credentials, making network calls or
  changing state. Require an explicit `--apply` for execution.
- [ ] Enable scheduled issuance only for opted-in entries with a provider
  that supports overlap. Select only known deadlines at or before now,
  skip active operations and report missing IDs or policies for review.
  Start with one dedicated key and one consumer.
  Stop after verification for explicit retirement in the first release.
  Use the same transitions for manual and scheduled runs.

**Done when** fault-injection tests can interrupt every step and resume
without duplicating issuance, losing the working key or retiring it early.
Cover concurrent runners, edits, unexpected Vercel scope, failed redeploy,
partial success, rollback, lost responses and dry runs. Ensure pending and
previous values never reach `get`, `env`, ordinary pushes or exports.

## Pilot and handoff

1. Use the `seeqret311` environment, isolated test vaults and synthetic
   credentials. Start with [the migration tests](../../tests/test_migration_v006.py)
   and [Vercel tests](../../tests/test_cli_push_vercel.py). Run
   `pytest -vv --cov=seeqret --cov-report=xml tests/` and
   `flake8 --max-line-length=100 seeqret` before committing implementation.
2. Rehearse with disposable credentials and a non-production consumer.
   Verify that a failed deployment leaves the old key usable. Exercise both
   rollback and successful retirement. Keep live credentials out of CI fixtures.
3. For CI Monitor, confirm the actual reference, issuer ID, owner and consumers
   of each key. The application prefers `GITLAB_PAT` over `GITLAB_TOKEN`.
   Do not assume an older fallback is unused by other environments.
4. After an authorized production rollout, check a fresh hourly run of
   `/api/cron/ci-health` at seven minutes past the hour. Confirm successful
   private pipeline reads, review `unknown_projects`, and verify `sent: true`
   plus a fresh `norsktest.cimonitor.pipelines.unknown` sample in Datadog EU.
   HTTP 200 alone can hide missing metrics. Tie evidence to the new deployment
   and key ID where available. Keep retirement manual if adoption is unclear.

Defer general provider plugins, a daemon, GUI changes and per-request token
refresh. Short-lived [Slack OAuth tokens](https://docs.slack.dev/authentication/using-token-rotation/)
belong in the OAuth client that can persist the replacement refresh token.
The existing [Slack doctor](../../seeqret/cli_group_slack.py) age check is a
local policy, independent of Slack's expiry.
