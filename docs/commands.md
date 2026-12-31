
# Commands

## `seeqret init`
Initialize a new vault for a user in the current directory.

This will create a subdirectory named `seeqret` containing three key files
and the database. If on windows the `SEEQRET` environment variable will be
set to point to this folder.

You will be asked for username and email. The username defaults to your
hostname-qualified identity, `user@host` (e.g. `bjorn@mypc`). This keeps
two machines with the same username distinct: each vault has its own key
pair, so when you get a new computer you introduce yourself as e.g.
`bjorn@newpc` and recipients can tell the new key from the old one.

The vault can not be located inside a repository or on a network drive for
security reasons.

## Identities

Vault owners and users are identified by `user@host` names. Everywhere a
command takes a username (`export --to`, `load -u`, `slack link`,
`send --to`, ...) you can pass either:

- the full qualified name (`bjorn@mypc`), or
- the bare username (`bjorn`) — accepted as long as it matches exactly one
  user. If it matches several (e.g. `bjorn@oldpc` and `bjorn@newpc`),
  seeqret refuses to guess and lists the candidates.

Vaults created before hostname qualification simply have bare usernames;
they keep working unchanged. The key fingerprint remains the actual source
of truth — `user@host` is human-friendly disambiguation.

## ``seeqret add key``

```bash
$❱ seeqret add key NAME "VALUE" --app "*" --env "*"
```

`--app` and `--env` defaults to `"*"`.

Adding a key that already exists in the given `app:env` will fail by
default. Pass `--force` to overwrite the existing value in place:

```bash
$❱ seeqret add key NAME "NEW_VALUE" --app myapp --env dev --force
```

Leave out the value to keep it out of shell history. It is then read from
stdin when piped or redirected:

```bash
# PowerShell: from the clipboard
PS> Get-Clipboard | seeqret add key NAME --app myapp --env dev

# cmd.exe, bash/zsh: from a file
$❱ seeqret add key NAME --app myapp --env dev < secret.txt
```

Without piped input, seeqret prompts for the value and doesn't show what
you type. One final line break is removed from piped input, other line
endings are stored as LF (`\n`), and an empty value is refused.

## ``seeqret add text``

Adds a multi-line value, such as recovery codes. The value is not given
on the command line, which keeps it out of shell history.

Pipe or redirect the value in:

```bash
# PowerShell: from the clipboard
PS> Get-Clipboard | seeqret add text RECOVERY_CODES --app github --env prod

# cmd.exe: from a file, or from the clipboard through PowerShell
C:\> seeqret add text RECOVERY_CODES --app github --env prod < codes.txt
C:\> powershell -NoProfile -Command Get-Clipboard | seeqret add text RECOVERY_CODES --app github --env prod

# bash/zsh
$❱ seeqret add text RECOVERY_CODES --app github --env prod < codes.txt
$❱ pbpaste | seeqret add text RECOVERY_CODES      # macOS
```

Without piped input, seeqret asks for the value: type or paste it, then
press Ctrl-D or Ctrl-Z (either works on every platform). Backspace
erases within the current line.

Line endings are stored as LF (`\n`), whatever the source used. A final
line break from the source is kept, and an empty value is refused.
`--app` and `--env` default to `"*"`, and adding a key that already
exists fails.

## `seeqret list [FILTERSPEC]`

List the contents of the vault, optionally only the secrets matching
FILTERSPEC (see [Filter spec](filter-strings.md)).

```bash
$❱ seeqret list myapp:prod:
$❱ seeqret list ":dev:POSTGRES_*" --env     # .env file format
```

The table shows the first and last 4 characters of each value
(`4bfe...4abe`). Values shorter than 16 characters appear as `...`.
Use `seeqret get` to see one full value or `seeqret list --env` to print
all matching values in full.

`-f FILTERSPEC` is still accepted for backward compatibility.

## `seeqret track APP:ENV:KEY`

Record an issuer deadline, a local replacement policy, or both. Run
`seeqret upgrade` once on an existing vault. Use an exact, existing
reference with all three parts filled in. Wildcards and lists are refused.

```powershell
seeqret track cimonitor:prod:GITLAB_PAT --provider gitlab-group --resource norsktest `
    --token-id 12345 --expires 2027-01-12 --rotate-before 30d --owner bjorn

seeqret track cimonitor:prod:DD_API_KEY --provider datadog-eu --no-expiry `
    --issued-at 2026-09-01 --rotate-every 90d --owner bjorn
```

For the GitLab example, `--resource` names the group and `--token-id` is
the issuer's identifier within it. Never pass a credential value. Both
fields are encrypted in the local vault. Provider labels are `manual`
(the default), `gitlab-group`, `gitlab-personal` and `datadog-eu`.
Tracking is offline. No provider is contacted.

- `--expires` records an expiry instant. A date means midnight UTC at
  the start of that day. Include an offset for times, such as
  `2027-01-12T12:00:00Z` or `2027-01-12T13:00:00+01:00`.
- `--no-expiry` explicitly records that the credential never expires.
  `--unknown-expiry` removes that assertion or a previously entered date.
- `--rotate-before Nd` subtracts whole days from expiry. Without a lead
  time the deadline is the expiry itself.
- `--rotate-every Nd` adds a positive number of days to the last confirmed
  `--rotated-at` date, falling back to `--issued-at`. The earlier deadline
  wins when both rules apply. The vault modification time is never used.

Run `track` again to correct a field. Omitted settings stay in place.
For example, `seeqret track cimonitor:prod:GITLAB_PAT --owner alex --clear rotate-before`
changes the owner and removes the lead time. Repeat `--clear` to remove
several settings. See `track --help` for the list.

A value replacement clears dates and the token ID. Confirm the new
credential's details and record them again. Ownership, provider, resource
and rotation rules remain available for review. Deleting the secret removes
its tracking data. These settings stay out of exports and transfers.

## `seeqret expiry [FILTERSPEC]`

List local deadlines in order of next action, with undated entries last.
This reads metadata only. It works offline without the vault's decryption key.
The check column stays `unchecked` until provider checks are implemented.

```bash
seeqret expiry 'cimonitor:prod:*'
seeqret expiry --within 30d --json --strict
```

`--within Nd` includes overdue entries and the exact cutoff instant.
A credential is expired at its expiry instant. Without a window you see
all matching entries. An unknown expiry, a lead time with no expiry or a
missing interval baseline makes a tracked policy incomplete. A credential
with explicit `never` and no rotation policy has no scheduled action.

`--json` writes only the report to stdout. It contains `as_of`, `within_days`,
`summary` and `entries`. Each entry includes the reference, owner, provider,
revision, UTC dates, expiry kind and source, rotation intervals, `rotate_by`,
`check`, `checked_at`, `status` and `reasons`. Summary counts cover every
match before the time window. Compare `shown` with `total` and check
`unknown` for missing deadlines, including untracked entries.

| Exit | Meaning |
| --- | --- |
| 0 | Report completed. With `--strict`, no tracked entry needs attention. |
| 1 | `--strict` found expired, due, invalid or incomplete tracking, or a deadline inside the requested window. |
| 2 | Invalid arguments. |
| 3 | Cannot complete the operation, for example an unreadable vault. |

Untracked entries alone never cause exit 1. An incomplete tracked entry can
cause exit 1 even if it has no date to display in a filtered report.
Expiry is advisory. It does not prevent normal reads or rotate a credential.

### Daily reporting and optional Slack counts

Have an existing scheduler run the offline report once a day under an
authorized vault user. Set `SEEQRET` to the intended vault and capture stdout
privately. For example, a daily cron entry for 08:00 could use

```text
0 8 * * * SEEQRET=/srv/.seeqret /opt/venv/bin/seeqret expiry --within 30d --json --strict
```

Route findings separately from scheduler failures. Alert on missing runs,
stale `as_of` timestamps and exit codes 2 or 3. Keep issuer reminders enabled.

To send aggregate counts, schedule a separate job after configuring
`seeqret slack login` and `seeqret slack doctor`. Explicitly pass the ID
of the approved private channel selected at login.

```bash
seeqret slack notify-expiry --channel C0123456789
```

This command uses Slack and needs the vault key. It sends only new counts
for the most urgent threshold reached (30, 7 or 1 day before rotation),
due dates, expiry and recovery. No secret values, references or owners
are sent. Encrypted markers are stored locally after Slack confirms delivery.
Run only one notifier at a time. An interruption between delivery and saving
the marker can repeat an alert.

## `seeqret get FILTER`

Print the value of a single secret.

```bash
$❱ seeqret get myapp:prod:DB_PASSWORD
```

Fails if FILTER matches no secret, or more than one. From Python use
`seeqret.get()` instead (see [Python API](python-api.md)).

## `seeqret add user`

```bash
$❱ seeqret add user
```
Add a user to the database. You can only export secrets to known users.

You will be prompted for username (`--username`), email (`--email`), and
the user's public key (`--pubkey`).

Record the username exactly as the other user presents it — the easiest
way is to have them run `seeqret introduction`, which prints a complete
`seeqret add user --username bob@hispc --email ... --pubkey ...` command
you can paste directly.

## `seeqret users`

List known users.

## `seeqret rm user USERNAME`

Remove a user from the vault.

```bash
$❱ seeqret rm user bob@hispc
```

`USERNAME` can be a bare or qualified name (see [Identities](#identities));
a bare name is accepted when it matches exactly one user. You will be
shown the user and asked to confirm; pass `--yes` to skip the prompt.

The vault owner cannot be removed.

## `seeqret export --to USER`

Create an export file that can be sent to "bob"
```bash
$❱ seeqret export --to bob
```

`bob` can be a bare or qualified username (see [Identities](#identities));
a bare name is accepted when it matches exactly one user.

Create an export file for yourself (useful for moving the vault to a
new computer/server).
```bash
$❱ seeqret export --to self
```

Export to every other known user in one go with `--to all`:
```bash
$❱ seeqret export --to all -f myapp:prod:
```

`all` expands to all known users except the vault owner. It can be
combined with other `--to` values; duplicate recipients are removed.

## `seeqret export users --to USER`

Send the users in your vault (usernames, emails and public keys) to
another user, e.g. to get a new team member's vault up to date:
```bash
$❱ seeqret export users --to bob -o users.json
```

The user list is encrypted to `bob` and authenticated with your key, so
`bob` knows the public keys came from you. `bob` imports it with
`seeqret load`:
```bash
$❱ seeqret load -u alice -f users.json
```

Users that already exist in `bob`'s vault are skipped. If one of them has
a different public key than in the export, `load` prints a warning and
keeps the existing key. `--to` accepts the same values as
`seeqret export --to` (including `all`); `-o` needs a single recipient.

To send the users over chat instead of as a file, use `-s command`. It
prints one `seeqret load` line per user for `bob` to paste into a
terminal:
```bash
$❱ seeqret export users --to bob -s command
seeqret load -ualice@a -scommand -vusers:1:Zm9v...
seeqret load -ualice@a -scommand -vusers:1:YmFy...
```


## `seeqret load`

Load exported secrets into the local vault. This only works if you are the
intended recipient.

```bash
$❱ seeqret load -u alice -f export.json
$❱ seeqret load -u alice -v '<exported-value>' -s command
```

`load` also imports a `seeqret export users` file (see above).

The sender (`-u`) can be given as a bare or qualified username (see
[Identities](#identities)).

If an incoming secret has the same `app:env:key` as one already in the
vault, the existing value is **overwritten** with the imported one. This
makes `seeqret load` safe to re-run when the sender ships an updated
value for a secret you already have.


## `seeqret remote add ALIAS USERHOST`

Register a host you can push secrets to (and pull/verify from) over ssh.
`--set` is the remote command that stores a secret, `--get` (optional) the
one that prints it:

```bash
$❱ seeqret remote add myhost myuser@myhost.example.com \
       --set ". /srv/venv/myvenv/bin/activate && myvault set-secret --key {key} --stdin" \
       --get "... myvault get-secret --key {key} --stdout"
```

`{key}` and `{value}` are substituted shell-quoted, so don't quote them
yourself. Without a `{value}` placeholder the value is piped on stdin, which
keeps it off the remote command line.

`seeqret remote list` shows the registered remotes, `seeqret remote rm ALIAS`
removes one. Each remote becomes a sub-command of `push`, `pull` and
`verify`.

## `seeqret push TARGET [FILTERSPEC]`

Copy the secrets matching FILTERSPEC to an external system. TARGET is
`vercel` or a registered ssh remote; several remotes can be given
comma-separated.

```bash
$❱ seeqret push myhost myapp:prod:*
$❱ seeqret push web1,web2 myapp:prod:* --dry-run
$❱ seeqret push vercel myapp:prod:* --target production
```

`push vercel` needs the Vercel CLI and a linked project (`vercel link`).
Its `--target` (production, preview, development, release; aliases prod,
dev, rc) is required, so a push never reaches an environment you did not
name. `release` is a Vercel custom environment and must exist in the
project. Existing variables with the same name are overwritten.

## `seeqret pull REMOTE KEY...`

Fetch KEYs from an ssh remote (using its `--get` command) into the vault.
Values are never printed.

```bash
$❱ seeqret pull myhost DB_PASSWORD API_TOKEN --app myapp --env prod
```

`--app`/`--env` choose where the secrets are stored (default `*`).
Existing secrets are only overwritten with `--force`.

## `seeqret verify TARGET [FILTERSPEC]`

Check that an external system has the same values as the vault. Only key
names and `ok`/`MISSING`/`MISMATCH` are printed, never values.

```bash
$❱ seeqret verify myhost myapp:prod:*
$❱ seeqret verify vercel myapp:prod:* --target production
```

`verify vercel` defaults to `--target development`.

## `seeqret upgrade`

Upgrade the database to the latest version.

---

## Top level help
```bash
seeqret❱ seeqret --help
Usage: seeqret [OPTIONS] COMMAND [ARGS]...

Options:
  --version       Show the version and exit.
  -L, --log TEXT
  -h, --help      Show this message and exit.

Commands:
  add           Add a new secret.
  backup        Back up the vault to a password-protected HTML file.
  edit          Edit a secret or user in the vault.
  env           Read filters from env.template and export values from the...
  export        Export the vault TO a user (use `seeqret load` to import)
  get           Get the value of a secret (specified by FILTER).
  importenv     Import secrets from a .env file.
  info          List hierarchical command structure.
  init          Initialize a new vault in DIR
  introduction  Print an introduction to the vault.
  list          List the contents of the vault
  load          Save exported secrets to local vault.
  owner         List the owner of the vault
  public-key    Show the admin's public key.
  pull          Pull secrets from external systems into the vault.
  push          Push secrets from the vault to external systems.
  receive       Receive and import encrypted secrets from a transport.
  remote        Manage ssh remote targets for push/verify.
  rm            Remove a secret or user from the vault.
  send          Send encrypted secrets to a user via file or Slack.
  serializers   List available serializers.
  server        Server commands.
  setenv        Set global environment variables from secrets matching...
  slack         Slack-based secret exchange transport.
  upgrade       Upgrade the database to the latest version
  users         List the users in the vault
  verify        Verify that vault secrets match external systems.
  whoami        Display the current user and their role in the vault.
```

## add sub-commands
```bash
seeqret❱ seeqret add --help
Usage: seeqret add [OPTIONS] COMMAND [ARGS]...

  Add a new secret.

Options:
  -h, --help  Show this message and exit.

Commands:
  key   Add a new NAME -> VALUE mapping.
  text  Add a new multi-line secret with key NAME, eg recovery codes.
  user  Add a new user to the vault from a public key.
```
