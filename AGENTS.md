# AGENTS.md

Seeqret is a Python CLI and library for storing and transferring code secrets
(passwords, API keys). Secrets live encrypted in a SQLite vault, protected by
an encrypted folder on Windows and restrictive file permissions on Linux.

## Commands

Use the `seeqret314` virtual environment (Python 3.14) for development and
testing.

```bash
pip install -r requirements.txt     # dev tools
pip install -e .                    # also needed: runtime deps are in setup.py

pytest tests/
pytest tests/test_cli.py::test_function_name -v
flake8 --max-line-length 100 seeqret/
```

Run both `pytest` and `flake8` before committing; CI fails on either. CI tests
on Linux with Python 3.12 to 3.15, so avoid syntax newer than 3.12 and keep
Windows-only code behind platform checks.

## Architecture

- `seeqret/main.py`: Click entry point. Larger command groups live in
  `seeqret/cli_group_*.py`; `cli_remote_ssh.py` builds the push, verify and
  pull commands for registered ssh remotes.
- `seeqret/storage/`: `SqliteStorage` does the database work. `get_secret.py`
  backs the public `seeqret.get()`.
- `seeqret/seeqrypt/`: `aes_fernet.py` encrypts values at rest,
  `nacl_backend.py` encrypts transfers between users.
- `seeqret/models/`: `Secret.value` decrypts on read and encrypts on write.
- `seeqret/serializers/`: export formats, registered with `@serializer`. A new
  one must also be imported in `serializers/__init__.py`.
- `seeqret/slack/`: Slack transport for `seeqret send` and `seeqret receive`.
- `documentation/`: design plans, which may describe unbuilt features.
  `docs/` is the published user documentation.

The vault directory comes from the `SEEQRET` environment variable (on Linux it
defaults to `/srv/.seeqret`). Wrap vault access in `with seeqret_dir():`, which
changes the working directory to the vault.

Secrets are selected with `app:env:key` filters that accept globs. See
`docs/filter-strings.md`.

## Compatibility with jseeqret

[jseeqret](https://github.com/thebjorn/jseeqret) is the JavaScript port and
shares the vault database and exchange formats. Schema, serializer and Slack
format changes must be mirrored there.

- Record user-visible and API changes in `CHANGES.md`, which is used to sync
  the two projects.
- To change the schema, add `seeqret/migrations/db_v_NNN.py` and call it from
  `initialize_database.py`.
- Use single quotes for string literals in SQL. SQLite may read a
  double-quoted literal as a column name.

## Testing

CLI tests use Click's `CliRunner(env=dict(TESTING="TRUE"))` and invoke `init`
to create a vault in a temporary directory.
`TESTING=TRUE` skips Windows security hardening and stops `init` from
overwriting the developer's real `SEEQRET` setting. `tests/test_cli_rm_key.py`
is a short example.

## Style

Follow `STYLEGUIDE.md`, which overrides PEP 8. Also add type hints to functions
and methods. When commands or the Python API change, update
`docs/commands.md` or `docs/python-api.md`.
