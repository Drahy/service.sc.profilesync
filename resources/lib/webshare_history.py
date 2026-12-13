"""Read local Kodi bookmarks for standalone Webshare files without resolving URLs."""
from contextlib import closing
from datetime import datetime
from pathlib import Path
import re
import sqlite3
from urllib.parse import parse_qsl, urlsplit

PLUGIN = 'plugin.video.sc.websharebridge'
VIDEO = re.compile(r'\.(mkv|mp4|m4v|avi|mov|webm|ts|m2ts|mpg|mpeg)$', re.I)
IDENT = re.compile(r'[A-Za-z0-9_-]{1,128}')


def file_info(ident, name, size):
    try:
        size = int(size or 0)
    except (TypeError, ValueError, OverflowError):
        return None
    if (not isinstance(ident, str) or not IDENT.fullmatch(ident)
            or not isinstance(name, str) or not 1 <= len(name) <= 512
            or not VIDEO.search(name) or re.search(r'[\x00-\x1f/\\|?]|(?:token|pass(?:word)?|wst)=', name, re.I)
            or not 0 <= size < 10**13):
        return None
    return {'id': ident, 'name': name, 'size': size}


def bookmark(path, played_at, count, position, duration):
    """Only take the bridge's own generic action. Matched shows belong to SC."""
    try:
        parts = urlsplit(path)
        fields = dict(parse_qsl(parts.query, keep_blank_values=True, max_num_fields=8))
        if (parts.scheme != 'plugin' or parts.netloc != PLUGIN or parts.path not in ('', '/')
                or parts.fragment or fields.get('action') != 'play'
                or set(fields) - {'action', 'ident', 'name', 'size', 'continue'}):
            return None
        entry = file_info(fields.get('ident'), fields.get('name'), fields.get('size'))
        stamp = int(datetime.fromisoformat(played_at).timestamp() * 1000)
        pos, total = float(position or 0), float(duration or 0)
        if not entry or not 0 < stamp < 10**15 or not 0 <= pos <= total < 10**8:
            return None
        if not (0 < pos < total):
            if not count:
                return None
            pos = 0.0
        entry.update(played=stamp, position=pos, duration=total, finished=not bool(pos))
        return entry
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def read_bookmarks(database):
    """A read-only connection avoids creating a database during migration."""
    result = {}
    sql = """SELECT f.strFilename, f.lastPlayed, f.playCount, b.timeInSeconds, b.totalTimeInSeconds
             FROM files AS f LEFT JOIN bookmark AS b ON b.idFile=f.idFile AND b.type=1
             WHERE f.strFilename LIKE 'plugin://plugin.video.sc.websharebridge/%'
             AND f.lastPlayed IS NOT NULL AND (b.timeInSeconds>0 OR f.playCount>0)
             ORDER BY f.lastPlayed DESC, f.idFile DESC LIMIT 500"""
    with closing(sqlite3.connect(Path(database).as_uri() + '?mode=ro', uri=True, timeout=0.15)) as conn:
        for row in conn.execute(sql):
            entry = bookmark(*row)
            if entry:
                result.setdefault(entry['id'], entry)
    return result


def valid_entry(ident, value):
    if not isinstance(value, dict) or set(value) != {
            'id', 'name', 'size', 'played', 'position', 'duration', 'finished'}:
        return False
    return (ident == value['id'] and type(value['size']) is int
            and file_info(ident, value['name'], value['size']) is not None
            and type(value['played']) is int and 0 < value['played'] < 10**15
            and type(value['position']) in (int, float) and type(value['duration']) in (int, float)
            and 0 <= value['position'] <= value['duration'] < 10**8
            and (value['finished'] is True and value['position'] == 0
                 or value['finished'] is False and 0 < value['position'] < value['duration']))


def native(folder):
    try:
        versions = {int(p.stem[8:]): p for p in Path(folder).glob('MyVideos*.db')
                    if re.fullmatch(r'MyVideos[0-9]+', p.stem)}
        if versions:
            return read_bookmarks(versions[max(versions)])
    except (OSError, ValueError, sqlite3.Error):
        pass
    return {}


def combined(local, records):
    result = dict(local)
    for key, record in records.items():
        if not key.startswith('webshare|') or not isinstance(record, dict):
            continue
        ident, entry = key[9:], record.get('value')
        if valid_entry(ident, entry) and entry['played'] > result.get(ident, {}).get('played', 0):
            result[ident] = entry
    return result
