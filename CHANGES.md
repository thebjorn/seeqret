# CHANGES

API changes to seeqret. Use this to synchronize with
[jseeqret](https://github.com/thebjorn/jseeqret).

## Unreleased

- `seeqret track` records local policy and `seeqret expiry` reports deadlines
  offline. `seeqret slack notify-expiry --channel ID` sends opt-in counts.
- Migration 008 adds nullable UTC ISO 8601 TEXT columns `expires_at` and
  `rotated_at` to `secrets` and local policy in `secret_lifecycle` by secret ID.
  A null expiry starts as unknown. Replacing ciphertext clears observations
  and changes the revision via SQLite triggers, including for older clients.
  Ordinary edits never establish a rotation date. Existing vaults can still
  be read and need `seeqret upgrade` before tracking. Transfer formats are
  unchanged. See [migration 008](seeqret/migrations/db_v_008.py) and
  [the compatibility tests](tests/test_migration_v008.py) for jseeqret.
- `seeqret list` abbreviates values to their first and last 4 characters
  (`4bfe...4abe`). Values shorter than 16 characters are shown as `...`.
  `seeqret list --env` and `seeqret get` still print full values.

## 2.0.6

- `seeqret push vercel` and `seeqret verify vercel` accept
  `--target release` (alias `rc`), the Vercel custom environment.
- `seeqret add text NAME` reads the value from stdin when it is piped or
  redirected (`Get-Clipboard | seeqret add text NAME`,
  `seeqret add text NAME < codes.txt`). CRLF and CR line endings are
  stored as LF; an empty value is refused.
- `seeqret add text` typed at the terminal: Enter now keeps the line
  break (it used to be dropped, joining all lines), Ctrl-D saves on
  Unix (it used to abort with nothing saved), Ctrl-Z works too, and
  Backspace erases within the line.
- `seeqret add key NAME` without a VALUE reads it from stdin when piped or
  redirected, and otherwise prompts for it with hidden input. One final
  line break is removed from piped input, CRLF and CR are stored as LF,
  and an empty value is refused. `seeqret add key NAME VALUE` still works.
- `seeqret add key` no longer prints the secret value, and its success
  message shows the key name (it used to show `<Command key>`).

## 2.0.4

- `seeqret export users -s command` prints one
  `seeqret load -u<owner> -scommand -vusers:1:<ciphertext>` line per user
  instead of a JSON file. The ciphertext is a base64 NaCl Box (owner to
  recipient) over one user's JSON object. `load` recognises the
  `users:` prefix. `-s` accepts `json-crypt` (default) and `command`.

## 2.0.3

- New `seeqret export users --to USER` exports the vault's users to USER,
  and `seeqret load -u SENDER -f FILE` imports them, skipping users that
  already exist (with a warning if the public key differs). The file is
  JSON: `{"kind": "users", "version": 1, "from": <user>, "to": <user>,
  "users": <ciphertext>}`, where the ciphertext is a base64 NaCl Box from
  the sender's private key to the recipient's public key over the JSON
  list `[{"username", "email", "pubkey", "name"}, ...]` (all users except
  the recipient). `load` tells it apart from a secrets export by
  `kind == "users"`.
- `seeqret export` is now a command group (`seeqret export --to ...`
  works as before).
- `seeqret load -f FILE` now reads FILE. It used to parse the file name as
  the export and failed.

## 2.0.2

- A missing vault gives a clear error instead of a traceback: the vault
  commands raise `VaultNotFound` (a `ClickException`) when the vault
  directory does not exist or `SEEQRET` is required but unset, and the
  message says how to create or point to a vault.

## 2.0.1

- `seeqret env` exits 1 when `env.template` produces duplicate keys (it
  refused to write `.env` but exited 0), like jseeqret env.
- The duplicate-key error lists, per key, the `env.template` line numbers
  and the `app:env:key` (or constant) that produced it.

## 2.0.0

- `seeqret.get()` returns the decrypted value instead of a `Secret`
  object, as its docstring always said.
- `seeqret.get()` accepts an `app:env:key` reference, like the CLI:
  `seeqret.get('yerbu:prod:CRON_SECRET')` is the same as
  `seeqret.get('CRON_SECRET', app='yerbu', env='prod')`. Empty parts mean
  `*`. A malformed reference, or a reference combined with explicit
  `app=`/`env=`, raises `ValueError`.
- A missing secret raises `seeqret.SecretNotFound` (a `KeyError`, and an
  `IndexError` for backward compatibility) instead of a bare
  `IndexError: list index out of range`. The message names the
  `app:env:key` that was looked up, the vault path, and a
  `seeqret list` command to find the key.
- When several secrets match (e.g. `seeqret.get('::KEY')` with KEY in
  both prod and dev), `seeqret.get()` raises `seeqret.AmbiguousSecret`
  (a `LookupError`) listing the matching `app:env:key`s, instead of
  returning an arbitrary one. This matches `seeqret get` on the CLI.

## 1.0.5

- New `seeqret pull <alias> KEY...` fetches secrets from an ssh remote
  (using its `--get` template) into the vault, without printing them.
  `--app`/`--env` choose where they are stored; `--force` overwrites.
- `seeqret push` and `seeqret verify` accept several comma-separated
  remote aliases, e.g. `seeqret push web1,web2 myapp:prod:*`.

## 0.5.0

- **Migration v006: `secrets.updated_at`** (unix seconds, nullable) --
  records when a secret's value last changed. Mirrors jseeqret v2.5.0;
  the shared schema version ladder stays aligned. Storage semantics:
  `add_secret`/`upsert_secret` honor a timestamp already carried by the
  `Secret` (imports preserve the sender's modification time) and stamp
  "now" otherwise; `update_secret` (local edits) always stamps "now".
  The storage layer feature-detects the column, so vaults that have not
  run `seeqret upgrade` keep working.
- Exports (`encrypt_to_dict`, and therefore `json-crypt`) carry
  `updated_at` per secret. The field is additive: older parsers of
  either tool ignore it. jseeqret uses it as ADVISORY input to its
  import-merge flow (conflicts are resolved by a human or an explicit
  `--strategy mine|theirs|newer`; timestamps only pick defaults).
- `Secret` gains an optional `updated_at` keyword argument, included in
  `to_plaintext_dict()` and `__json__()`.

## 0.4.4

- `seeqret backup` now produces a **password-protected, self-decrypting
  HTML file** (AES-256-GCM + PBKDF2-SHA256, decrypted client-side via the
  Web Crypto API) instead of writing plaintext JSON. The format matches
  jseeqret's encrypted backup, so a backup from either tool opens in the
  same viewer. Use `--out` for the path and `--password` to skip the
  prompt.

## 0.4.3

- The `seeqret keys` command (which printed the admin private key) is
  replaced by `seeqret public-key`, which prints only the public key.
  The private key is never displayed.
- New `seeqret rm user USERNAME` command to remove a user from the
  vault. `USERNAME` can be a bare or qualified (`user@host`) name; a
  bare name is accepted when it matches exactly one user. The command
  shows the user and asks for confirmation (skip with `--yes`). The
  vault owner cannot be removed.
- `seeqret export --to` now accepts the special value `all`, which
  expands to every known user except the vault owner. It can be mixed
  with other `--to` values; duplicate recipients are removed.

## 0.4.2

- Vault owners and users are now identified by hostname-qualified
  usernames on the form `user@host`, e.g. `bjorn@mypc`
  ([#25](https://github.com/thebjorn/seeqret/issues/25)). This keeps the
  same username on two machines (each with its own key pair) distinct.
  - `seeqret init` defaults the username to `user@host` (previously the
    `USERNAME` environment variable).
  - Commands that take a username (`export --to`, `load -u`,
    `slack link`, `send --to`) accept either the full qualified name or
    a bare username, as long as the bare name matches exactly one user.
    An ambiguous bare name fails with a list of the candidates.
  - Existing vaults with bare usernames keep working unchanged (lookups
    try the qualified identity first and fall back to the bare name).
- `setup.py` reads README.md as utf-8 (fixes `pip install` on Windows
  when the default codepage is cp1252).
- Refreshed README and command reference docs (identity format, current
  `export --to` syntax, up-to-date command listings).

## 0.4.1

- New `seeqret push vercel` command to push secrets to a linked Vercel
  project.

## 0.4.0

- `seeqret load` now **overwrites** an existing secret with the imported
  value when the incoming secret has the same `app:env:key`, making it
  safe to re-run when the sender ships an updated value.

## 0.3.10

- New Slack-based secret exchange transport: `seeqret slack
  login/link/status/doctor/logout` plus `seeqret send` and
  `seeqret receive` for NaCl-encrypted secret blobs.
- `seeqret add key --force` overwrites an existing value in place
  (adding an existing key still fails by default).

## 0.3.9

- `seeqret list` now accepts an optional positional filterspec argument.
  `seeqret list yerbu:prod:` is equivalent to `seeqret list -f yerbu:prod:`.
  The `-f`/`--filter` flag is still supported for backward compatibility.
  When both are provided, `-f` takes precedence.
