"""Plain-text report rendering; missing and stale telemetry stay unknown."""
from datetime import datetime, timezone

FRESH_SECONDS = 300


def chunks(text, limit=3800):
    """Bound each Telegram message in UTF-16 units, ideally at a newline."""
    part, units = [], 0
    for line in str(text).splitlines(keepends=True):
        length = len(line.encode('utf-16-le')) // 2
        if part and units + length > limit:
            yield ''.join(part)
            part, units = [], 0
        for char in line:
            size = 2 if ord(char)>0xffff else 1
            if units+size > limit:
                yield ''.join(part)
                part, units = [], 0
            part.append(char)
            units += size
    if part:
        yield ''.join(part)


def fresh_status(row, now=None):
    now = now or datetime.now(timezone.utc)
    value = row.get('last_checked_at')
    try:
        if isinstance(value,str):
            value = datetime.fromisoformat(value.replace('Z','+00:00'))
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        age = (now-value).total_seconds()
        if not 0 <= age <= FRESH_SECONDS:
            return 'Unknown'
    except (AttributeError,TypeError,ValueError):
        return 'Unknown'
    status = str(row.get('last_status') or '').strip().lower()
    return {'online':'Online','offline':'Offline'}.get(status,'Unknown')
