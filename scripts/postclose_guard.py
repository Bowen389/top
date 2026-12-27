"""Decide whether the current post-close report still needs work."""
import datetime as dt
import json
from pathlib import Path
from zoneinfo import ZoneInfo

KEYS = ('lh', 'n3', 'v3', 's2', 'bf', 'fb')


def needs_scan(now, plan, book):
    now = now.astimezone(ZoneInfo('Asia/Shanghai'))
    if now.weekday() >= 5 or now.time() < dt.time(17, 10):
        return False
    day = now.date().isoformat()
    if not plan or plan.get('date') != day or book.get('last_session') != day:
        return True
    try:
        stamp = dt.datetime.fromisoformat(plan['updated_at'])
        if stamp.tzinfo is None:
            return True
        stamp = stamp.astimezone(ZoneInfo('Asia/Shanghai'))
        if stamp.date() != now.date() or stamp.time() < dt.time(17, 10):
            return True
    except (KeyError, TypeError, ValueError):
        return True
    v2 = plan.get("institution_v2", {})
    if day >= "2026-12-25" and (not v2.get("tracker") or v2.get("error") or
                                  v2.get("retry_error") or v2.get("issues")):
        return True
    for key in KEYS:
        section = plan.get('strategies', {}).get(key)
        if not isinstance(section, dict) or section.get('error') or section.get('provisional'):
            return True
    return False


def read(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


if __name__ == '__main__':
    root = Path(__file__).resolve().parents[1]
    now = dt.datetime.now(ZoneInfo('Asia/Shanghai'))
    day = now.date().isoformat()
    needed = needs_scan(now, read(root/'reports'/f'{day}.json'), read(root/'reports'/'book.json'))
    # A delayed overnight run must recover the latest closed session. daily.py
    # resolves its date with the exchange calendar after dependencies are ready.
    if now.time() < dt.time(15, 5):
        needed = True
    print('true' if needed else 'false')
