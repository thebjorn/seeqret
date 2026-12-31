"""UTC deadline calculations for local, metadata-only expiry reports."""

import re
from datetime import date, datetime, timedelta, timezone


_DATE = r'[0-9]{4}-[0-9]{2}-[0-9]{2}'
_DATES = ('expires_at', 'issued_at', 'rotated_at')
_DURATIONS = ('rotate_before_days', 'rotate_every_days')
_LABELS = ('owner', 'provider', 'revision', 'expiry_source', 'expiry_kind')
MAX_DAYS = (date.max - date.min).days
_INSTANT = re.compile(
    _DATE + r'T[0-9]{2}:[0-5][0-9](?::[0-5][0-9](?:\.[0-9]{1,6})?)?'
    r'(?:Z|[+-][0-9]{2}:[0-5][0-9])'
)


def parse_instant(text: str) -> datetime:
    """Read a calendar date at midnight UTC or an explicitly zoned timestamp.
    """
    if re.fullmatch(_DATE, text):
        return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
    if not _INSTANT.fullmatch(text) or text.endswith('-00:00'):
        raise ValueError('Expected YYYY-MM-DD or a timestamp with a UTC offset.')
    return datetime.fromisoformat(text.replace('Z', '+00:00')).astimezone(timezone.utc)


def as_utc(instant: datetime) -> str:
    """Encode a known instant without consulting the machine's local time zone.
    """
    if instant.utcoffset() is None:
        raise ValueError('A UTC offset is required.')
    return instant.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


def _deadline(entry: dict, reasons: list[str]) -> tuple[datetime | None, datetime | None]:
    """Choose the earliest action and keep missing inputs visible.
    """
    dates = {}
    for field in _DATES:
        text = entry[field]
        dates[field] = parse_instant(text) if text is not None else None
        if dates[field] is not None:
            entry[field] = as_utc(dates[field])

    expires = dates['expires_at']
    kind = entry['expiry_kind']
    if kind not in ('date', 'never', 'unknown') or (kind == 'date') != (expires is not None):
        raise ValueError('Inconsistent expiry metadata.')

    lead = entry['rotate_before_days']
    interval = entry['rotate_every_days']
    if lead is not None and (not isinstance(lead, int) or not 0 <= lead <= MAX_DAYS):
        raise ValueError('Invalid lead time.')
    if interval is not None and (not isinstance(interval, int) or not 0 < interval <= MAX_DAYS):
        raise ValueError('Invalid rotation interval.')

    deadlines = []
    if expires is not None:
        deadlines.append(expires - timedelta(days=lead or 0))
    elif kind == 'unknown':
        reasons.append('unknown_expiry')
    elif lead is not None:
        reasons.append('missing_expiry')

    if interval is not None:
        baseline = dates['rotated_at'] or dates['issued_at']
        if baseline is None:
            reasons.append('missing_baseline')
        else:
            deadlines.append(baseline + timedelta(days=interval))
    return expires, min(deadlines, default=None)


def validate_policy(policy: dict) -> None:
    """Reject invalid calculations while allowing an incomplete policy.

       A new interval may overflow when combined with a previously stored
       date, even if both settings were valid in isolation.
    """
    try:
        _deadline(dict(policy), [])
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError('Invalid dates or rotation intervals for this secret.') from exc


def _evaluate(row: dict, now: datetime, cutoff: datetime | None) -> tuple[datetime | None, dict]:
    # Explicit projection keeps private provider settings out of the report.
    entry = dict.fromkeys(_LABELS + _DATES + _DURATIONS)
    reasons = []
    entry.update(
        reference=f"{row['app']}:{row['env']}:{row['key']}",
        tracked=bool(row['tracked']), expiry_kind='unknown',
        check='unchecked', checked_at=None, rotate_by=None, reasons=reasons,
    )
    if not entry['tracked']:
        entry['status'] = 'untracked'
        reasons.append('untracked')
        return None, entry

    for name in _LABELS + _DATES + _DURATIONS:
        entry[name] = row.get(name)
    try:
        if any(entry[k] is not None and not isinstance(entry[k], str) for k in _LABELS):
            raise ValueError('Invalid lifecycle label.')
        expires, deadline = _deadline(entry, reasons)
    except (ValueError, TypeError, OverflowError):
        # SQLite can return a blob even for a TEXT column. Never echo damaged
        # fields or let one bad record prevent delivery of the remaining rows.
        entry.update(dict.fromkeys(_DATES + _DURATIONS))
        for name in _LABELS:
            if not isinstance(entry[name], str):
                entry[name] = None
        entry.update(expiry_kind='unknown', status='invalid', reasons=['invalid_metadata'])
        return None, entry

    if deadline is not None:
        entry['rotate_by'] = as_utc(deadline)
    if expires is not None and expires <= now:
        status = 'expired'
    elif deadline is not None and deadline <= now:
        status = 'due'
    elif cutoff is not None and deadline is not None and deadline <= cutoff:
        status = 'upcoming'
    else:
        status = 'incomplete' if reasons else 'ok'
    if status in ('expired', 'due', 'upcoming'):
        reasons.append(status)
    entry['status'] = status
    return deadline, entry


def build_report(rows: list[dict], now: datetime, within_days: int | None = None) -> dict:
    """Report one snapshot at the supplied instant, counting gaps before filtering.

       The window only limits the displayed entries. In strict mode a gap in
       a tracked policy still requires attention even without a sortable date.
    """
    as_of = as_utc(now)
    now = now.astimezone(timezone.utc)
    cutoff = None
    if within_days is not None:
        if within_days < 0:
            raise ValueError('The reporting window cannot be negative.')
        cutoff = now + timedelta(days=within_days)

    entries = []
    summary = dict(total=len(rows), tracked=0, untracked=0, unknown=0,
                   expired=0, due=0, upcoming=0, invalid=0, incomplete=0, ok=0)
    for row in rows:
        deadline, entry = _evaluate(row, now, cutoff)
        summary[entry['status']] += 1
        if entry['tracked']:
            summary['tracked'] += 1
        if deadline is None and entry['status'] != 'ok':
            summary['unknown'] += 1
        if cutoff is None or (deadline is not None and deadline <= cutoff):
            entries.append((deadline, entry))

    last = datetime.max.replace(tzinfo=timezone.utc)
    entries.sort(key=lambda item: (item[0] is None, item[0] or last, item[1]['reference']))
    summary['shown'] = len(entries)
    summary['attention'] = summary['tracked'] - summary['ok']
    return dict(as_of=as_of, within_days=within_days, summary=summary,
                entries=[entry for _, entry in entries])
