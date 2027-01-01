"""Read matching SC resume bookmarks for the active profile. No history writes."""

from contextlib import closing
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import unquote

CATEGORIES = ('lasts', 'lastf', 'lastd', 'lastk')
PLAY = re.compile(r'/Play/([A-Za-z0-9_-]+)(?:/([0-9]+)/([1-9][0-9]*))?')
PLUGIN = 'plugin://plugin.video.stream-cinema/'
QUERY = re.compile(r'(?:id=([0-9a-fA-F]+)&)?url=([^&#?]+)(?:&id=([0-9a-fA-F]+))?')
ERRORS = (OSError, sqlite3.Error, TypeError, ValueError, KeyError, AttributeError, OverflowError)


def identity(uri):
    """Recognize only direct SC play routes. An opaque route needs an explicit SC ID."""
    try:
        if not uri.startswith(PLUGIN + '?') or len(uri) > 2048:
            return
        query = QUERY.fullmatch(uri, len(PLUGIN) + 1)
        if not query or (query[1] and query[3]):
            return
        path, ident = unquote(query[2]), query[1] or query[3] or ''
        if not path.startswith('/'):
            path = bytes.fromhex(path).decode('ascii')
            ident = bytes.fromhex(ident).decode('ascii')
        match = PLAY.fullmatch(path)
        if not match:
            return
        route, season, episode = match.groups()
        if route.isdigit():
            if ident and ident != route:
                return
            ident = route
        if not re.fullmatch(r'[1-9][0-9]*', ident):
            return
        return ident, ('%dx%d' % (int(season), int(episode)) if episode else '')
    except (ValueError, TypeError, AttributeError):
        return


def _positive(value):
    return type(value) in (float, int) and 0 < value < 10**12 and math.isfinite(value)


def _read(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=0.15))


def _native(connection, wanted):
    """A later stop or completion of the same SC item invalidates its older alias."""
    result = {}
    for name, stamp, count, position, total in connection.execute(
            "SELECT CASE WHEN substr(f.strFilename,1,1)='?' THEN p.strPath || f.strFilename "
            "ELSE f.strFilename END, f.lastPlayed, f.playCount, b.timeInSeconds, b.totalTimeInSeconds "
            "FROM files f JOIN path p ON p.idPath=f.idPath "
            "LEFT JOIN bookmark b ON b.idFile=f.idFile AND b.type=1 "
            "WHERE f.lastPlayed IS NOT NULL AND (f.strFilename LIKE 'plugin://plugin.video.stream-cinema/?%' "
            "OR (p.strPath='plugin://plugin.video.stream-cinema/' AND f.strFilename LIKE '?%'))"):
        try:
            key = identity(name)
            if not key or key[0] not in wanted:
                continue
            when = datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp()
        except ERRORS:
            continue
        row = (when, None if count else position, total)
        previous = result.get(key)
        if not previous or when > previous[0]:
            result[key] = row
        elif when == previous[0] and row != previous:
            result[key] = (when, None, None)
    return result


def _version(records, category, ident, history):
    # Bind an optional hint from a paired device to the exact shared history.
    keys = ('list|%s|%s' % (category, ident), 'current|' + ident, history)
    stamps = [records.get(key, {}).get('v') for key in keys]
    if not stamps[0] or any(key in records and not stamp for key, stamp in zip(keys, stamps)):
        return None
    return hashlib.sha256(json.dumps(stamps, separators=(',', ':')).encode()).hexdigest()


def _candidate(key, row, category, data, rows, records, watched, resets, visit, now, hint=None):
    ident, episode = key
    when, position, total = row
    if not (all(_positive(v) for v in row) and when <= now and 10 <= position < total * 0.8):
        return
    member = records.get('list|%s|%s' % (category, ident))
    if not member or member.get('value') is not True:
        return
    suffix = ':' + episode.replace('x', ':') if episode else ''
    history = 'history|%s|%s' % (ident, episode.replace('x', '|') if episode else '-|-')
    if (ident in watched or ident + suffix.replace(':', '/') in watched
            or 'last_played' + suffix in data or data.get('play_count' + suffix)
            or 'watched' + suffix in data and not _positive(data['watched' + suffix])):
        return
    saved = data.get('watched' + suffix)
    if saved is not None and abs(saved - position) > 1:
        return
    if history in records:
        progress = records[history].get('value')
        if (not progress or progress.get('watched') or progress.get('played_at') or progress.get('count')
                or saved is None or progress.get('position') != saved):
            return
    if episode:
        season, number = episode.split('x')
        latest, pointer = visit
        current = records.get('current|' + ident)
        # A show runtime cannot identify a particular episode. Match its SC
        # checkpoint and use Kodi only to date it, never to rewrite that time.
        if (not saved or when <= latest or (pointer and not latest and pointer != episode)
                or current and (not current.get('value') or current['value'] != data.get('last_ep'))
                or data.get('series:' + season, {}).get(number)
                or int(season) >= resets.get(ident, math.inf)):
            return
    else:
        if saved is not None or category == 'lasts':
            return
        details = rows.get('sc_history_titles_' + category, {}).get('details', {})
        item = details.get(ident, {}).get('item', {})
        duration = item.get('info', {}).get('duration')
        if (item.get('type') != 'video' or str(item.get('id')) != ident
                or item.get('url') != '/Play/' + ident or not _positive(duration) or abs(duration - total) > 2):
            return
    version = _version(records, category, ident, history)
    if hint is not None and (not version or version != hint):
        return
    return dict(category=category, episode=episode, played=when, position=saved or position,
                total=total, version=version, previous=pointer if episode else None)


def resolve(connection, rows, records, visit, hints=None, now=None):
    """Return display hints only for existing, unrestricted Last Seen members."""
    wanted = {}
    for category in CATEGORIES:
        for ident in rows.get(category, {}).get('list', []):
            wanted.setdefault(str(ident), set()).add(category)
    watched = set(map(str, rows.get('all_watched', {}).get('list', [])))
    resets = {}
    for name in set(rows.get('season_history_resets', {})).union(records):
        match = re.fullmatch(r'history\|(\d+)\|(\d+)\|-', name)
        if match:
            show, start = match.groups()
            resets[show] = min(int(start), resets.get(show, math.inf))

    now = time.time() if now is None else now
    if not wanted:
        return {}
    native = _native(connection, wanted)
    candidates = {}
    visits = {}

    def consider(key, row, version=None):
        ident, episode = key
        categories = wanted.get(ident, set())
        if len(categories) != 1:
            return
        category = next(iter(categories))
        data = rows.get('SCKODIItem-' + ident, {})
        try:
            if episode and ident not in visits:
                visits[ident] = visit(data)
            proof = _candidate(key, row, category, data, rows, records, watched, resets, visits.get(ident), now, version)
        except ERRORS:
            return
        if proof:
            candidates.setdefault(ident, []).append(proof)

    for key, row in native.items():
        if row[1] is not None:
            consider(key, row)
    # Optional one-time import. Never let a peer supersede local movie data.
    for ident, hint in (hints or {}).items():
        if not isinstance(hint, dict) or not hint.get('version') or ident in candidates:
            continue
        episode = hint.get('episode')
        if not isinstance(episode, str) or (episode and not re.fullmatch(r'[0-9]+x[1-9][0-9]*', episode)):
            continue
        if not episode and (ident, '') in native:
            continue
        row = tuple(hint.get(k) for k in ('played', 'position', 'total'))
        consider((ident, episode), row, hint['version'])

    result = {}
    for ident, items in candidates.items():
        items.sort(key=lambda proof: proof['played'], reverse=True)
        if len(items) == 1 or items[0]['played'] > items[1]['played']:
            result[ident] = items[0]
    return result


def read_local(database, profile, sync, records, visit):
    """Read the current profile once per directory. A missing or busy DB is harmless."""
    try:
        versions = {int(m[1]): path for path in Path(database).glob('MyVideos*.db')
                    if (m := re.fullmatch(r'MyVideos([0-9]+)\.db', path.name))}
        if not versions or not records:
            return {}
        with _read(Path(profile) / 'storage.db') as storage:
            rows = {key: json.loads(value) for key, value in storage.execute(
                "SELECT item_key, item_value FROM storage WHERE item_key LIKE 'SCKODIItem-%' "
                "OR item_key LIKE 'sc_history_titles_last_' OR item_key IN "
                "('lastf','lasts','lastd','lastk','season_history_resets','all_watched')")}
        try:
            hints = json.loads((Path(sync) / 'bookmark-evidence.json').read_text(encoding='utf-8'))
        except ERRORS:
            hints = {}
        with _read(versions[max(versions)]) as videos:
            return resolve(videos, rows, records, visit, hints if isinstance(hints, dict) else {})
    except ERRORS:
        return {}
