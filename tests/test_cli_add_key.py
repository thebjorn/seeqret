from click.testing import CliRunner

from seeqret.db_utils import debug_fetch_users, debug_secrets
from seeqret.main import cli, user, users, init, list, get
from seeqret import cli_group_add
from seeqret.cli_group_add import key, text as add_text
from seeqret.storage.get_secret import get_secret
from tests.clirunner_utils import print_result
from seeqret.run_utils import seeqret_dir


def test_add_key():
    runner = CliRunner(env=dict(TESTING="TRUE"))
    with runner.isolated_filesystem():
        result = runner.invoke(init, [
            '.',
            '--user=test',
            '--email=test@example.com',
        ])
        if result.exit_code != 0: print_result(result)
        assert result.exit_code == 0

        assert len(debug_secrets()) == 0
        result = runner.invoke(list)
        assert result.exit_code == 0
        assert len(debug_fetch_users()) == 1
        
        result = runner.invoke(key, [
            'FOO', 'BAR',
            '--app=myapp',
            '--env=dev'
        ])
        if result.exit_code != 0: print_result(result)
        assert result.exit_code == 0
        assert len(debug_secrets()) == 1

        result = runner.invoke(get, ['myapp:dev:FOO'])
        if result.exit_code != 0: print_result(result)
        assert result.exit_code == 0
        assert result.output == 'BAR\n'

        result = runner.invoke(key, [
            'BAZ', 'BAR2',
            '--app=myapp',
            '--env=dev'
        ])
        if result.exit_code != 0: print_result(result)
        assert result.exit_code == 0
        assert len(debug_secrets()) == 2

        result = runner.invoke(get, ['myapp:dev:BAZ'])
        if result.exit_code != 0: print_result(result)
        assert result.exit_code == 0
        assert result.output == 'BAR2\n'

        result = runner.invoke(list, ['-f::FO*,BA*'])
        if result.exit_code != 0: print_result(result)
        assert result.exit_code == 0
        assert 'BAR' in result.output
        assert 'BAR2' in result.output

        result = runner.invoke(list, ['-f::FOO,BAZ'])
        if result.exit_code != 0: print_result(result)
        assert result.exit_code == 0
        assert 'BAR' in result.output
        assert 'BAR2' in result.output

        result = runner.invoke(list, ['-f::F*,BAZ'])
        if result.exit_code != 0: print_result(result)
        assert result.exit_code == 0
        assert 'BAR' in result.output
        assert 'BAR2' in result.output

        with seeqret_dir():
            assert get_secret('BAZ', 'myapp', 'dev').value == 'BAR2'


def test_add_key_force_overwrites_existing():
    runner = CliRunner(env=dict(TESTING="TRUE"))
    with runner.isolated_filesystem():
        result = runner.invoke(init, [
            '.',
            '--user=test',
            '--email=test@example.com',
        ])
        if result.exit_code != 0: print_result(result)
        assert result.exit_code == 0

        result = runner.invoke(key, [
            'FOO', 'BAR',
            '--app=myapp',
            '--env=dev'
        ])
        if result.exit_code != 0: print_result(result)
        assert result.exit_code == 0
        assert len(debug_secrets()) == 1

        # Without --force, adding the same key again must fail.
        result = runner.invoke(key, [
            'FOO', 'NEW_VALUE',
            '--app=myapp',
            '--env=dev'
        ])
        assert result.exit_code != 0
        assert len(debug_secrets()) == 1
        with seeqret_dir():
            assert get_secret('FOO', 'myapp', 'dev').value == 'BAR'

        # With --force, the existing value is overwritten in place.
        result = runner.invoke(key, [
            'FOO', 'NEW_VALUE',
            '--app=myapp',
            '--env=dev',
            '--force',
        ])
        if result.exit_code != 0: print_result(result)
        assert result.exit_code == 0
        assert len(debug_secrets()) == 1
        with seeqret_dir():
            assert get_secret('FOO', 'myapp', 'dev').value == 'NEW_VALUE'


def _init_vault(runner):
    result = runner.invoke(init, [
        '.',
        '--user=test',
        '--email=test@example.com',
    ])
    if result.exit_code != 0: print_result(result)
    assert result.exit_code == 0


def _typed_keys(monkeypatch, keys):
    """Make add text think it reads from a terminal, where click.getchar
       returns one item of `keys` per call. An exception class in `keys`
       is raised instead (click raises EOFError for Ctrl-D on Unix).
    """
    pending = iter(keys)

    def fake_getchar(echo=False):
        key = next(pending)
        if isinstance(key, type) and issubclass(key, BaseException):
            raise key()
        return key

    monkeypatch.setattr(cli_group_add, '_stdin_is_tty', lambda: True)
    monkeypatch.setattr(cli_group_add.click, 'getchar', fake_getchar)


def _stored_value(name):
    with seeqret_dir():
        return get_secret(name, 'myapp', 'dev').value


def test_add_key_piped_value():
    runner = CliRunner(env=dict(TESTING="TRUE"))
    with runner.isolated_filesystem():
        _init_vault(runner)

        # only the final line break is removed
        for piped, stored in [
            ('s3cret', 's3cret'),
            ('s3cret\r\n', 's3cret'),
            (' a\r\nb \n\n', ' a\nb \n'),
        ]:
            result = runner.invoke(key, [
                'FOO', '--app=myapp', '--env=dev', '--force',
            ], input=piped)
            if result.exit_code != 0: print_result(result)
            assert result.exit_code == 0
            assert 's3cret' not in result.output
            assert _stored_value('FOO') == stored


def test_add_key_argument_wins_over_stdin():
    runner = CliRunner(env=dict(TESTING="TRUE"))
    with runner.isolated_filesystem():
        _init_vault(runner)

        result = runner.invoke(key, [
            'FOO', 'BAR', '--app=myapp', '--env=dev',
        ], input='ignored\n')
        if result.exit_code != 0: print_result(result)
        assert result.exit_code == 0
        assert 'BAR' not in result.output
        assert 'myapp:dev[FOO]' in result.output
        assert _stored_value('FOO') == 'BAR'


def test_add_key_prompts_at_terminal(monkeypatch):
    monkeypatch.setattr(cli_group_add, '_stdin_is_tty', lambda: True)
    runner = CliRunner(env=dict(TESTING="TRUE"))
    with runner.isolated_filesystem():
        _init_vault(runner)

        result = runner.invoke(key, [
            'FOO', '--app=myapp', '--env=dev',
        ], input='s3cret\n')
        if result.exit_code != 0: print_result(result)
        assert result.exit_code == 0
        assert 'Value for FOO' in result.output
        assert 's3cret' not in result.output
        assert _stored_value('FOO') == 's3cret'


def test_add_key_empty_stdin_fails():
    runner = CliRunner(env=dict(TESTING="TRUE"))
    with runner.isolated_filesystem():
        _init_vault(runner)

        result = runner.invoke(key, [
            'FOO', '--app=myapp', '--env=dev',
        ], input='\n')
        assert result.exit_code != 0
        assert 'empty' in result.output
        assert len(debug_secrets()) == 0


def test_add_text():
    runner = CliRunner(env=dict(TESTING="TRUE"))
    with runner.isolated_filesystem():
        _init_vault(runner)

        text_input = '1234567890\n1234567890\n1234567890\n'

        result = runner.invoke(add_text, [
            'FOO',
            '--app=myapp',
            '--env=dev'
        ], input=text_input)
        if result.exit_code != 0: print_result(result)
        assert result.exit_code == 0

        result = runner.invoke(get, ['myapp:dev:FOO'])
        if result.exit_code != 0: print_result(result)
        assert result.exit_code == 0
        assert result.output == text_input + '\n'


def test_add_text_piped_crlf_is_normalized():
    # PowerShell (Get-Clipboard | seeqret add text ...) and `type file |`
    # in cmd.exe send CRLF line endings.
    runner = CliRunner(env=dict(TESTING="TRUE"))
    with runner.isolated_filesystem():
        _init_vault(runner)

        result = runner.invoke(add_text, [
            'CODES', '--app=myapp', '--env=dev',
        ], input='aaaa-1111\r\nbbbb-2222\r\n')
        if result.exit_code != 0: print_result(result)
        assert result.exit_code == 0
        assert _stored_value('CODES') == 'aaaa-1111\nbbbb-2222\n'


def test_add_text_typed_enter_keeps_line_breaks(monkeypatch):
    # The Enter key sends '\r' (msvcrt on Windows, raw mode on Unix).
    runner = CliRunner(env=dict(TESTING="TRUE"))
    with runner.isolated_filesystem():
        _init_vault(runner)
        _typed_keys(monkeypatch, [
            'a', 'b', '\r', 'c', 'd', '\r', '\x04',
        ])

        result = runner.invoke(add_text, [
            'CODES', '--app=myapp', '--env=dev',
        ])
        if result.exit_code != 0: print_result(result)
        assert result.exit_code == 0
        assert _stored_value('CODES') == 'ab\ncd\n'


def test_add_text_unix_ctrl_d_saves(monkeypatch):
    # On Unix click.getchar raises EOFError for Ctrl-D, which used to
    # abort the command without saving.
    runner = CliRunner(env=dict(TESTING="TRUE"))
    with runner.isolated_filesystem():
        _init_vault(runner)
        _typed_keys(monkeypatch, ['x', '\r', 'y', EOFError])

        result = runner.invoke(add_text, [
            'CODES', '--app=myapp', '--env=dev',
        ])
        if result.exit_code != 0: print_result(result)
        assert result.exit_code == 0
        assert _stored_value('CODES') == 'x\ny'


def test_add_text_pasted_chunk_with_backspace(monkeypatch):
    # On Unix a paste arrives as one multi-character chunk, and Ctrl-Z
    # (\x1a) ends input like Ctrl-D.
    runner = CliRunner(env=dict(TESTING="TRUE"))
    with runner.isolated_filesystem():
        _init_vault(runner)
        _typed_keys(monkeypatch, [
            'one\rtwo\r', 'thrX', '\x7f', 'ee', '\x1a',
        ])

        result = runner.invoke(add_text, [
            'CODES', '--app=myapp', '--env=dev',
        ])
        if result.exit_code != 0: print_result(result)
        assert result.exit_code == 0
        assert _stored_value('CODES') == 'one\ntwo\nthree'


def test_add_text_empty_value_fails():
    runner = CliRunner(env=dict(TESTING="TRUE"))
    with runner.isolated_filesystem():
        _init_vault(runner)

        result = runner.invoke(add_text, [
            'CODES', '--app=myapp', '--env=dev',
        ], input='')
        assert result.exit_code != 0
        assert 'empty' in result.output
        assert len(debug_secrets()) == 0


# def test_add_file():
#     runner = CliRunner(env=dict(TESTING="TRUE"))
#     with runner.isolated_filesystem():
#         result = runner.invoke(init, [
#             '.',
#             '--user=test',
#             '--email=test@example.com',
#         ])
#         if result.exit_code != 0: print_result(result)
#         assert result.exit_code == 0

#         with open('test.txt', 'w') as f:
#             f.write('a = "1234567890"\nb = "1234567890"\nc = "1234567890"')

#         result = runner.invoke(add_env, [
#             'test.txt',
#             '--app=myapp',
#             '--env=dev'
#         ])
#         if result.exit_code != 0: print_result(result)
#         assert result.exit_code == 0

#         print("DEBUG_SECRETS", debug_secrets())
#         result = runner.invoke(get, ['myapp:dev:a'])
#         if result.exit_code != 0: print_result(result)
#         assert result.exit_code == 0
#         assert result.output == '1234567890'
