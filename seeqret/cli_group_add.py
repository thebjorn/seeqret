import click

# from seeqret.serializers.serializer import SERIALIZERS
from .filterspec import FilterSpec
from .models import Secret
from .storage.sqlite_storage import SqliteStorage
from .run_utils import seeqret_dir


EOF_KEYS = ('\x04', '\x1a')    # Ctrl-D, Ctrl-Z
BACKSPACE_KEYS = ('\x08', '\x7f')


def _stdin_is_tty() -> bool:
    """True when stdin is a terminal (the user types or pastes the value),
       False when the value is piped or redirected in.
    """
    return click.get_text_stream('stdin').isatty()


def _normalize_newlines(text: str) -> str:
    """Convert CRLF and lone CR line endings to LF.
    """
    return text.replace('\r\n', '\n').replace('\r', '\n')


def _is_special_key(key: str) -> bool:
    """Arrow keys, function keys etc. (Windows: \\x00/\\xe0 prefix,
       Unix: escape sequence). They are not part of the value.
    """
    if len(key) == 2 and key[0] in ('\x00', '\xe0'):
        return True
    return key.startswith('\x1b')


def _read_typed_text() -> str:
    """Read a multi-line value key by key from the terminal until Ctrl-D
       or Ctrl-Z.

       Enter sends '\\r' (msvcrt on Windows, raw mode on Unix), so line
       endings are normalized. On Unix click.getchar raises EOFError for
       Ctrl-D and returns a whole pasted chunk in one call.
    """
    value = []
    while True:
        try:
            key = click.getchar(echo=False)
        except EOFError:
            break

        if _is_special_key(key):
            continue

        at_eof = False
        for eof_key in EOF_KEYS:
            if eof_key in key:
                key = key[:key.index(eof_key)]
                at_eof = True

        for ch in _normalize_newlines(key):
            if ch in BACKSPACE_KEYS:
                # only erase within the current line, the terminal
                # can't move the cursor back up
                if value and value[-1] != '\n':
                    value.pop()
                    click.echo('\b \b', nl=False)
                continue
            value.append(ch)
            click.echo(ch, nl=False)

        if at_eof:
            break

    click.echo()
    return ''.join(value)


def _read_key_value(name: str) -> str:
    """Read the value for `add key` from stdin.

       Piped input loses one final line break (echo and Get-Clipboard add
       it, it is not part of the secret). At a terminal the user gets a
       prompt that doesn't show what is typed.
    """
    if _stdin_is_tty():
        return click.prompt(f'Value for {name}', hide_input=True)

    value = _normalize_newlines(click.get_text_stream('stdin').read())
    return value.removesuffix('\n')


@click.command()
@click.pass_context
@click.argument('name')
@click.option('--app', default='*', show_default=True,
              help='The app to add the secret to')
@click.option('--env', default='*', show_default=True,
              help='The env(ironment) to add the secret to (e.g. dev/prod)')
def text(ctx, name: str, app: str | None = None, env: str | None = None):  # noqa: F811
    """Add a new multi-line secret with key NAME, eg recovery codes.

       Pipe or redirect the value in (line endings are normalized to LF):

       \b
         Get-Clipboard | seeqret add text NAME     (PowerShell)
         seeqret add text NAME < codes.txt         (cmd.exe, bash)

       Without piped input, type or paste the value and finish with
       Ctrl-D or Ctrl-Z.
    """
    with seeqret_dir():
        storage = SqliteStorage()
        fspec = FilterSpec(f'{app}:{env}:{name}')
        secrets = storage.fetch_secrets(**fspec.to_filterdict())
        if secrets:
            ctx.fail(click.style(
                f'Secret {", ".join(s.key for s in secrets)} already exists!',
                fg='red'
            ))

        if _stdin_is_tty():
            click.secho(
                f'Enter the secret value for {name} in {app}:{env}.',
                fg='blue'
            )
            click.secho('Finish with Ctrl-D or Ctrl-Z.', fg='blue')
            value = _read_typed_text()
        else:
            value = _normalize_newlines(
                click.get_text_stream('stdin').read()
            )

        if not value.strip():
            ctx.fail(click.style(
                f'The value is empty, {name} was not added.', fg='red'
            ))

        secret = Secret(
            app=app or '*',
            env=env or '*',
            key=name,
            plaintext_value=value,
            type='str'
        )
        storage.add_secret(secret)
        click.secho(f"added {name} to {app}:{env}", fg='green')
        # as_table('app,env,key,value,type', [secret])


@click.command()
@click.pass_context
@click.argument('name')
@click.argument('value', required=False)
@click.option('--app', default='*', show_default=True,
              help='The app to add the secret to')
@click.option('--env', default='*', show_default=True,
              help='The env(ironment) to add the secret to (e.g. dev/prod)')
@click.option('--force', is_flag=True, default=False,
              help='Overwrite the value if the key already exists')
def key(ctx, name: str, value: str | None = None, app: str | None = None,
        env: str | None = None, force: bool = False):  # noqa: F811
    """Add a new NAME -> VALUE mapping.

       You can (should) specify the app and environment properties when adding
       a new mapping.

       Leave out VALUE to keep it out of the shell history. It is then read
       from stdin when piped or redirected (one final line break is
       removed), otherwise you are prompted for it:

       \b
         Get-Clipboard | seeqret add key NAME      (PowerShell)
         seeqret add key NAME < secret.txt         (cmd.exe, bash)
    """
    if (':' in name
            or (isinstance(app, str) and ':' in app)
            or (isinstance(env, str) and ':' in env)):

        ctx.fail(click.style(
            'Colon `:` is not valid in key, app, or env', fg='red'
        ))

    if value is None:
        value = _read_key_value(name)

        if not value.strip():
            ctx.fail(click.style(
                f'The value is empty, {name} was not added.', fg='red'
            ))

    click.secho(
        f'Adding a new key: {name}, app: {app}, env: {env}',
        fg='blue'
    )

    with seeqret_dir():
        storage = SqliteStorage()
        fspec = FilterSpec(f'{app}:{env}:{name}')
        secrets = storage.fetch_secrets(**fspec.to_filterdict())
        secret = Secret(
            app=app or '*',
            env=env or '*',
            key=name,
            plaintext_value=value,
            type='str'
        )
        if secrets:
            if not force:
                ctx.fail(click.style(
                    f'Secret {", ".join(s.key for s in secrets)} already exists!',
                    fg='red'
                ))
            storage.update_secret(secret)
        else:
            storage.add_secret(secret)

        # verify that it worked
        secrets = storage.fetch_secrets(app=app, env=env, key=name)
        if secrets:
            click.secho(
                f'..successfully added: {app}:{env}[{name}]', fg='green'
            )
        else:
            ctx.fail(click.style(
                f'Error: {app}:{env}[{name}] not written to database', fg='red'
            ))


# @click.command()
# @click.pass_context
# @click.option('--app', default='*', show_default=True,
#               help='The app to add the secret to')
# @click.option('--env', default='*', show_default=True,
#               help='The env(ironment) to add the secret to (e.g. dev/prod)')
# @click.argument('file', type=click.File('r'))
# def env(ctx, app, env, file):
#     """Add a new FILE to the vault (.env file format).
#     """
#     serializer_cls = SERIALIZERS.get('env')
#     if not serializer_cls:
#         ctx.fail(click.style(
#             'No serializer found for .env files', fg='red'
#         ))
#     assert serializer_cls is not None
#     serializer = serializer_cls()
#     with seeqret_dir():
#         storage = SqliteStorage()
#         secrets = serializer.load(file.read(), app=app, env=env)
#         click.echo(f"SECRETS {secrets}")
#         for secret in secrets:
#             click.echo(f"ADDING:SECRET {secret}")
#             storage.add_secret(secret)
