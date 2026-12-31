"""Boundary cases for offline deadline calculations."""

from datetime import datetime, timezone

import pytest

from seeqret.lifecycle.deadlines import as_utc, build_report, parse_instant


NOW = datetime(2026, 12, 31, tzinfo=timezone.utc)


def _row(key: str = 'TOKEN', **fields) -> dict:
    return dict(app='app', env='prod', key=key, tracked=True,
                expiry_kind='date', expires_at='2027-01-12', **fields)


def test_earliest_deadline_and_rotation_baseline() -> None:
    """Rotation supersedes issue time and either policy can win.
    """
    rows = [
        _row('B', rotate_before_days=30, rotate_every_days=90,
             issued_at='2026-01-01', rotated_at='2026-11-01'),
        _row('A', rotate_every_days=90, issued_at='2026-09-01'),
        _row('C', rotate_before_days=30, rotate_every_days=30, issued_at='2026-11-13'),
    ]
    entries = build_report(rows, NOW)['entries']
    assert [(e['reference'], e['rotate_by'], e['status']) for e in entries] == [
        ('app:prod:A', '2026-11-30T00:00:00Z', 'due'),
        ('app:prod:B', '2026-12-13T00:00:00Z', 'due'),
        ('app:prod:C', '2026-12-13T00:00:00Z', 'due'),
    ]


def test_inclusive_expiry_and_window() -> None:
    """Expiry and cutoff instants are inclusive, even with sub-second deadlines.
    """
    rows = [
        _row('AFTER') | dict(expires_at='2027-01-30T00:00:00.000001Z'),
        _row('END') | dict(expires_at='2027-01-30T01:00:00+01:00'),
        _row('NOW') | dict(expires_at='2026-12-31'),
        _row('DUE', rotate_before_days=12),
    ]
    report = build_report(rows, NOW, 30)
    assert [entry['status'] for entry in report['entries']] == ['due', 'expired', 'upcoming']
    assert report['summary']['attention'] == 3
    assert report['summary']['total'] == 4
    assert build_report(rows, NOW, 0)['summary']['shown'] == 2
    assert build_report(rows, NOW)['summary']['ok'] == 2


def test_gaps_and_explicit_never() -> None:
    """Unknown coverage and intentionally absent deadlines stay distinct.
    """
    never = _row() | dict(expiry_kind='never', expires_at=None)
    rows = [
        never,
        never | dict(key='LEAP', issued_at='2024-02-28', rotate_every_days=1),
        never | dict(key='GAP', rotate_every_days=90, updated_at=1),
        never | dict(key='LEGACY', tracked=False, expiry_kind='unknown'),
        never | dict(key='MANUAL', expiry_kind='unknown'),
    ]
    report = build_report(rows, NOW, 30)
    assert report['entries'][0]['rotate_by'] == '2024-02-29T00:00:00Z'
    assert report['summary'] == dict(
        total=5, shown=1, tracked=4, untracked=1, unknown=3, incomplete=2,
        due=1, expired=0, upcoming=0, invalid=0, ok=1, attention=3,
    )
    full = build_report(rows, NOW)['entries']
    assert full[1]['reasons'] == ['missing_baseline']
    assert full[3]['reasons'] == ['unknown_expiry']
    assert full[4]['expiry_kind'] == 'never'


def test_invalid_metadata_and_partial_policy() -> None:
    """Bad stored data does not hide other rows or defeat strict mode.
    """
    rows = [_row('BAD') | dict(expires_at='2026-02-29'), _row('GAP', rotate_every_days=7)]
    report = build_report(rows, NOW, 30)
    assert report['summary']['invalid'] == 1
    assert report['summary']['attention'] == 2
    assert report['entries'][0]['reasons'] == ['missing_baseline', 'upcoming']


@pytest.mark.parametrize('bad', [
    dict(expiry_kind='never'), dict(rotate_before_days=-1),
    dict(rotate_every_days=0), dict(owner=b'bad metadata'),
])
def test_invalid_policy(bad: dict) -> None:
    """Invalid storage types, inconsistent dates and bad durations need attention.
    """
    entry, = build_report([_row() | bad], NOW)['entries']
    assert entry['status'] == 'invalid'
    assert entry['rotate_by'] is None and entry['owner'] is None


def test_lead_without_expiry() -> None:
    """A retained lead time needs an expiry before it can be applied.
    """
    row = _row(rotate_before_days=7) | dict(expiry_kind='never', expires_at=None)
    entry, = build_report([row], NOW)['entries']
    assert entry['reasons'] == ['missing_expiry']
    with pytest.raises(ValueError):
        build_report([row], NOW, -1)


@pytest.mark.parametrize('value', [
    '2026-02-29', '2026-01-02T13:00', '2026-01-02T13:00:00-00:00',
    '2026-01-02T13:00:00+00:66', '20261231', 'today',
])
def test_invalid_dates(value: str) -> None:
    """Reject malformed dates and times lacking an explicit offset.
    """
    with pytest.raises(ValueError):
        parse_instant(value)


def test_normalize_utc() -> None:
    """Use UTC for dates and offset-aware timestamps.
    """
    assert parse_instant('2026-12-31') == NOW
    assert as_utc(parse_instant('2026-12-30T18:30-05:30')) == '2026-12-31T00:00:00Z'
    with pytest.raises(ValueError):
        build_report([], datetime(2027, 1, 1))
