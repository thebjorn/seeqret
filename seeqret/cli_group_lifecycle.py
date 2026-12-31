"""Track and report local deadlines without opening any credential values."""

import json
import re
import sqlite3
from datetime import datetime, timezone
from fnmatch import fnmatchcase

import click

from .filterspec import FilterSpec
from .lifecycle.deadlines import MAX_DAYS, build_report
from .run_utils import VaultNotFound
from .storage.sqlite_storage import SqliteStorage, UpgradeRequired


class LifecycleError(click.ClickException):
    """A vault failure prevented completion, distinct from a strict finding.
    """

    exit_code = 3


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _days(value: str) -> int:
    if not re.fullmatch(r'[0-9]{1,7}d', value) or int(value[:-1]) > MAX_DAYS:
        raise click.BadParameter('Use a whole number of days, e.g. 30d.')
    return int(value[:-1])


_CLEARABLE = {
    'owner': 'owner', 'resource': 'resource', 'token-id': 'token_id',
    'issued-at': 'issued_at', 'rotated-at': 'rotated_at',
    'rotate-before': 'rotate_before_days', 'rotate-every': 'rotate_every_days',
}


@click.command()
@click.argument('reference', metavar='APP:ENV:KEY')
@click.option('--provider', type=click.Choice(['manual', 'gitlab-group', 'gitlab-personal',
                                               'datadog-eu']), help='Defaults to manual.')
@click.option('--owner', help='Who is responsible for this credential.')
@click.option('--resource', help='Provider resource such as the GitLab group.')
@click.option('--token-id', help='Issuer-assigned ID. Never supply a token value.')
@click.option('--expires', 'expires_at', metavar='DATE')
@click.option('--no-expiry', is_flag=True, help='Record that the credential never expires.')
@click.option('--unknown-expiry', is_flag=True, help='Forget the recorded expiry.')
@click.option('--issued-at', metavar='DATE')
@click.option('--rotated-at', metavar='DATE',
              help='Last confirmed rotation at the issuer.')
@click.option('--rotate-before', 'rotate_before_days', type=_days, metavar='Nd',
              help='Lead time before expiry.')
@click.option('--rotate-every', 'rotate_every_days', type=_days, metavar='Nd',
              help='Interval since confirmed rotation or issue.')
@click.option('--clear', multiple=True, type=click.Choice(tuple(_CLEARABLE)),
              help='Remove a setting. Repeat for multiple settings.')
def track(reference: str, no_expiry: bool, unknown_expiry: bool,
          clear: tuple[str, ...], **options: str | int | None) -> None:
    """Record or correct metadata for one existing secret.

    Omitted fields stay unchanged. Dates are midnight UTC. Timestamps need
    a time zone, for example 2027-01-12T12:00:00Z.
    """
    parts = reference.split(':')
    if len(parts) != 3:
        raise click.UsageError('Expected an exact app:env:key reference.')
    changes = {key: value for key, value in options.items() if value is not None}
    if sum(('expires_at' in changes, no_expiry, unknown_expiry)) > 1:
        raise click.UsageError('Choose one of --expires, --no-expiry or --unknown-expiry.')
    if changes.get('rotate_every_days') == 0:
        raise click.BadParameter('Must be positive.', param_hint='--rotate-every')
    if any(isinstance(value, str) and not value.strip() for value in changes.values()):
        raise click.UsageError('Use --clear to remove a setting.')
    if 'expires_at' in changes:
        changes.update(expiry_kind='date', expiry_source='manual')
    elif no_expiry or unknown_expiry:
        changes.update(expires_at=None, expiry_kind='never' if no_expiry else 'unknown',
                       expiry_source='manual' if no_expiry else None)
    for name in set(clear):
        field = _CLEARABLE[name]
        if field in changes:
            raise click.UsageError(f'Cannot set and clear --{name} together.')
        changes[field] = None

    try:
        SqliteStorage().track_secret(*parts, **changes)
    except UpgradeRequired as exc:
        raise LifecycleError(str(exc)) from exc
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    except (OSError, sqlite3.Error, VaultNotFound) as exc:
        raise LifecycleError('Could not update the vault. Check SEEQRET and permissions.') from exc
    click.echo(f'Tracking {reference}.')


def _select(rows: list[dict], filterspec: str) -> list[dict]:
    # Expand the same shorthand and comma-separated alternatives as list.
    # Match on metadata alone, treating '_' and '%' as literal characters.
    for key, value in FilterSpec(filterspec).to_filterdict().items():
        patterns = value.split(',')
        rows = [row for row in rows if any(fnmatchcase(row[key], p) for p in patterns)]
    return rows


def _table(report: dict) -> None:
    def date(value: str | None, fallback: str = 'unknown') -> str:
        return value.removesuffix('T00:00:00Z') if value else fallback

    rows = [('SECRET', 'EXPIRES', 'ROTATE BY', 'CHECK', 'OWNER', 'STATUS')]
    for entry in report['entries']:
        kind = entry['expiry_kind']
        expires = date(entry['expires_at'], 'never' if kind == 'never' else 'unknown')
        status = entry['status']
        if status == 'invalid':
            expires = 'invalid'
        rotate_by = date(entry['rotate_by'], '-' if status == 'ok' else 'unknown')
        gaps = [reason.replace('_', ' ') for reason in entry['reasons']
                if reason in ('missing_baseline', 'missing_expiry', 'unknown_expiry')]
        if gaps:
            status += f" ({', '.join(gaps)})"
        rows.append((
            entry['reference'], expires, rotate_by,
            entry['check'], entry['owner'] or '-', status,
        ))
    widths = [max(map(len, column)) for column in zip(*rows)]
    for row in rows:
        click.echo('  '.join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())
    click.echo('{shown} of {total} shown, {untracked} untracked, {unknown} unknown deadlines, '
               '{attention} requiring attention.'.format(**report['summary']))


@click.command()
@click.argument('filterspec', default='*')
@click.option('--within', 'within_days', type=_days, metavar='Nd',
              help='Include past deadlines and those through the next Nd.')
@click.option('--json', 'as_json', is_flag=True, help='Print a machine-readable report.')
@click.option('--strict', is_flag=True, help='Exit 1 for tracked entries needing attention.')
def expiry(filterspec: str, within_days: int | None, as_json: bool, strict: bool) -> None:
    """Report deadlines offline without reading secret values.

    FILTERSPEC accepts the same app:env:key patterns as list.
    """
    if filterspec.count(':') > 2:
        raise click.UsageError('Expected a filter with at most three parts.')
    try:
        rows = SqliteStorage().fetch_lifecycle()
        selected = _select(rows, filterspec)
    except TypeError as exc:
        raise LifecycleError('Invalid secret reference in the vault.') from exc
    except (OSError, sqlite3.Error, VaultNotFound) as exc:
        raise LifecycleError('Could not read the vault. Check SEEQRET and permissions.') from exc
    try:
        report = build_report(selected, _now(), within_days)
    except OverflowError as exc:
        raise click.BadParameter('Window exceeds the date range.', param_hint='--within') from exc
    if as_json:
        click.echo(json.dumps(report))
    else:
        _table(report)
    if strict and report['summary']['attention']:
        raise click.exceptions.Exit(1)
