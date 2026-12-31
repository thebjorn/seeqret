"""Opt-in Slack notifications for local credential deadlines.
"""
from collections import Counter
from datetime import datetime, timedelta

from ..lifecycle.deadlines import build_report, parse_instant
from ..storage.sqlite_storage import SqliteStorage
from .client import SlackClient
from .config import slack_config_get, slack_config_set


_MARKERS = 'slack.expiry_markers'


def _threshold(entry: dict, now: datetime) -> tuple[str, str] | None:
    """Select the most urgent crossing, including expiry after a missed rotation.
    """
    if entry['status'] == 'expired':
        return 'expired', entry['expires_at']
    deadline = entry['rotate_by']
    if deadline:
        if entry['status'] == 'due':
            return 'due', deadline
        remaining = parse_instant(deadline) - now
        for days in (1, 7, 30):
            if remaining <= timedelta(days=days):
                return f'due within {days}d', deadline
    return None


def notify_expiry(storage: SqliteStorage, client: SlackClient,
                  channel: str, now: datetime) -> bool:
    """Send changed counts only. Keep per-reference markers encrypted in this vault.
    """
    report = build_report(storage.fetch_lifecycle(), now)
    markers = slack_config_get(storage, _MARKERS) or {}
    counts = Counter()
    for entry in report['entries']:
        if not entry['tracked'] or entry['status'] == 'invalid':
            continue
        reference = entry['reference']
        crossing = _threshold(entry, now)
        if crossing:
            threshold, deadline = crossing
            marker = [entry['revision'], deadline, threshold]
            if markers.get(reference) != marker:
                counts[threshold] += 1
                markers[reference] = marker
        elif entry['status'] == 'ok' and reference in markers:
            # Missing observations after a value change cannot prove recovery.
            counts['recovered'] += 1
            del markers[reference]

    if not counts:
        return False
    summary = ', '.join(f'{count} {label}' for label, count in counts.items())
    client.post_private_message(channel_id=channel, text=f'Seeqret deadline update ({summary}).')
    slack_config_set(storage, _MARKERS, markers)
    return True
