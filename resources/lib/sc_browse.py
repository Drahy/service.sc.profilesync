"""Portable Last seen browsing bridge, copied into SC common/resume_browse.py."""

import json
import copy
import glob
import hashlib
import math
import os
import re
import shutil
import sqlite3
import tempfile
import time
import uuid
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import unquote, urlsplit, urlunsplit

SC_INTEGRATION_API = 1
FOCUS_PROPERTY = "sc.profile.browse.focus"
SEASON_ENTRY_PROPERTY = "sc.profile.browse.season_entry"
SERIES = re.compile(r"^/FGet/(\d+)$")
SEASON = re.compile(r"^/FGet/(\d+)/(\d+)$")
LAST = re.compile(r"^(\d+)x([1-9]\d*)$")
PLAYED_EPISODE = re.compile(r"^last_played:(\d+):([1-9]\d*)$")
RATE_RETRY_MINIMUM = 60 * 60


def guarded_loader(load, rate_state=None, now=None):
    """Stop a single history view from repeating a confirmed service-wide failure."""
    failed = [False]
    clock = time.time if now is None else lambda: now

    def guarded(route):
        try:
            until = float(rate_state.get('until') or 0) if rate_state is not None else 0
        except Exception:
            until = 0
        if failed[0] or clock() < until:
            return None
        try:
            return load(route)
        except Exception as error:
            status = getattr(getattr(error, 'response', None), 'status_code', None)
            name = type(error).__name__
            request_error = (type(error).__module__.startswith('requests.')
                             and name in ('ConnectionError', 'ConnectTimeout', 'ReadTimeout', 'Timeout'))
            if status in (429, 500, 502, 503, 504) or request_error:
                failed[0] = True
            if status == 429 and rate_state is not None:
                response = getattr(error, 'response', None)
                retry_after = (getattr(response, 'headers', None) or {}).get('Retry-After', '')
                try:
                    delay = float(retry_after)
                except (ValueError, TypeError):
                    try:
                        delay = parsedate_to_datetime(retry_after).timestamp() - clock()
                    except (ValueError, TypeError, OverflowError, OSError):
                        delay = 0
                if not math.isfinite(delay):
                    delay = 0
                try:
                    rate_state['until'] = clock() + max(RATE_RETRY_MINIMUM, delay)
                except Exception:
                    pass
            raise
    return guarded


def most_recent_episode(data):
    """Use a real playback timestamp; keep SC's completed-episode pointer intact."""
    return episode_visit(data)[1]


def episode_visit(data):
    if not isinstance(data, dict):
        return 0, None
    fallback = data.get('last_ep')
    fallback = fallback if isinstance(fallback, str) and LAST.fullmatch(fallback) else None
    candidates = []
    for key, value in data.items():
        match = PLAYED_EPISODE.fullmatch(key) if isinstance(key, str) else None
        if not match or not isinstance(value, str):
            continue
        try:
            when = datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
        except (ValueError, TypeError, OverflowError, OSError):
            continue
        episode = '%sx%s' % (int(match.group(1)), int(match.group(2)))
        candidates.append((when, episode == fallback, episode))
    if not candidates:
        return 0, fallback
    when, _, episode = max(candidates)
    return when, episode


def current_visit(show):
    """A directory URL can outlive a whole run of Up Next episodes."""
    try:
        from resources.lib.common.storage import Storage
        store = Storage('SCKODIItem-' + str(show))
        store.load(force=True)
        when, latest = episode_visit(store.data)
        proof = _bookmarks().get(str(show))
        if proof and proof['episode'] and proof['played'] > when and proof['previous'] == latest:
            return proof['played'], proof['episode']
        return when, latest
    except Exception:
        return 0, None


def current_focus(route, episode):
    """Refresh a replayed season link without overriding a different season."""
    request = focus_request(route, episode)
    if request:
        _, _, show, season, _ = request['item'].split('/')
        when, latest = current_visit(show)
        if when and latest and latest.split('x')[0] == season:
            return focus_request(route, latest.split('x')[1])
    return request


def localize_art(item, resolve):
    """Keep history artwork local; never hand a remote image URL to Kodi."""
    item = copy.deepcopy(item)

    def convert(value):
        if isinstance(value, dict):
            return {key: converted for key, raw in value.items()
                    if (converted := convert(raw)) is not None}
        if not isinstance(value, str) or not value:
            return None
        source = value
        if source.lower().startswith('image://'):
            source = unquote(source[len('image://'):].rstrip('/'))
        if source.lower().startswith(('http://', 'https://')):
            return resolve(source) if resolve is not None else None
        if source.startswith(('//', '\\\\')) or ('://' in source and not source.lower().startswith(('special://', 'resource://'))):
            return None
        return source

    for field in ('art', 'i18n_art'):
        if field in item:
            item[field] = convert(item[field]) or {}
    # Actor thumbnails can also trigger Kodi's remote image loader.
    item.pop('cast', None)
    return item


class LocalArtCache:
    """Resolve Kodi-cached image URLs to files without downloading artwork."""

    def __init__(self, database, thumbnails, archive=None):
        self.database = database
        self.thumbnails = os.path.realpath(thumbnails)
        self.archive = archive
        self.connection = None
        self.seen = {}

    def __call__(self, url):
        if url in self.seen:
            return self.seen[url]
        result = None
        try:
            digest = hashlib.sha256(url.encode('utf-8')).hexdigest()
            if self.archive:
                for ext in ('.jpg', '.png', '.webp'):
                    archived = os.path.join(self.archive, digest + ext)
                    if os.path.isfile(archived):
                        self.seen[url] = archived
                        return archived
            if self.connection is None and os.path.isfile(self.database):
                self.connection = sqlite3.connect(self.database, timeout=0.2)
            row = self.connection.execute('SELECT cachedurl FROM texture WHERE url=?', (url,)).fetchone() if self.connection else None
            if row and isinstance(row[0], str):
                path = os.path.realpath(os.path.join(self.thumbnails, row[0]))
                if os.path.commonpath((self.thumbnails, path)) == self.thumbnails and os.path.isfile(path):
                    result = path
                    ext = os.path.splitext(path)[1].lower()
                    if self.archive and ext in ('.jpg', '.png', '.webp'):
                        try:
                            os.makedirs(self.archive, exist_ok=True)
                            archived = os.path.join(self.archive, digest + ext)
                            if not os.path.isfile(archived):
                                temp = tempfile.NamedTemporaryFile(dir=self.archive, prefix='.art-', delete=False)
                                temp.close()
                                try:
                                    shutil.copyfile(path, temp.name)
                                    os.replace(temp.name, archived)
                                finally:
                                    if os.path.exists(temp.name):
                                        os.unlink(temp.name)
                            result = archived
                        except OSError:
                            pass
        except (OSError, ValueError, sqlite3.Error):
            pass
        self.seen[url] = result
        return result

    def close(self):
        if self.connection:
            self.connection.close()
            self.connection = None


def _duration(info):
    """SCVideo needs the running time in seconds to expose its resume point."""
    try:
        value = float(info.get('duration'))
        return int(value) if math.isfinite(value) and value >= 1 else 0
    except (AttributeError, TypeError, ValueError, OverflowError):
        return 0


def remember_playback_metadata(source, target, storage_factory):
    """Keep a played title's public list metadata; never save stream data."""
    if (not isinstance(source, dict) or not isinstance(target, tuple) or len(target) != 2
            or not isinstance(source.get('info'), dict)):
        return
    category, ident = target
    if category not in ('lasts', 'lastf', 'lastd', 'lastk', 'p-lasts', 'p-lastf', 'p-lastd', 'p-lastk'):
        return
    if not str(ident).isdigit() or str(source.get('id') or '') != str(ident):
        return
    info = source['info']
    series = category.endswith('lasts')
    lang = source.get('i18n_info') or {}
    lang = lang if isinstance(lang, dict) else {}
    name = info.get('tvshowtitle') if series else _movie_title(info, lang)
    if not isinstance(name, str) or not name.strip():
        return
    ident = str(ident)
    store = storage_factory('sc_history_titles_' + category)
    titles = store.get('titles') or {}
    details = store.get('details') or {}
    titles = dict(titles) if isinstance(titles, dict) else {}
    details = dict(details) if isinstance(details, dict) else {}
    if ident not in titles:
        titles[ident] = name
        store['titles'] = titles
    saved = details.get(ident)
    if not isinstance(saved, dict) or not isinstance(saved.get('item'), dict):
        item = {'type': 'dir' if series else 'video', 'id': ident,
                'url': ('/FGet/' if series else '/Play/') + ident, 'lid': category,
                'info': {'title': name, 'mediatype': 'tvshow' if series else 'movie'}}
        for field in ('art', 'i18n_art', 'unique_ids'):
            if isinstance(source.get(field), dict):
                item[field] = copy.deepcopy(source[field])
        saved = {'at': time.time(), 'item': item}
    else:
        saved = copy.deepcopy(saved)
    if not series and _duration(info):
        saved['item'].setdefault('info', {})['duration'] = _duration(info)
    # "at" dates cache creation, which can be much later than the viewing.
    saved['visited'] = time.time()
    details[ident] = saved
    store['details'] = details


def _movie_title(info, translations):
    for language in ('cs', 'en', 'sk'):
        values = translations.get(language)
        if isinstance(values, dict) and isinstance(values.get('title'), str) and values['title'].strip():
            return values['title']
    return info.get('title') or info.get('originaltitle')


def recover_cached_metadata(database, lists, titles, details):
    """Recover known history labels and art from local catalogue responses only."""
    if not os.path.isfile(database):
        return
    wanted = {category: {str(value) for value in values if str(value).isdigit()}
              for category, values in lists}
    try:
        connection = sqlite3.connect(database, timeout=0.2)
        try:
            rows = connection.execute('SELECT data FROM simplecache')
            for (raw,) in rows:
                try:
                    response = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                if not isinstance(response, dict) or not isinstance(response.get('menu'), list):
                    continue
                for source in response['menu']:
                    if not isinstance(source, dict) or not isinstance(source.get('info'), dict):
                        continue
                    ident = str(source.get('id') or '')
                    info = source['info']
                    mediatype = info.get('mediatype')
                    for category, ids in wanted.items():
                        if ident not in ids:
                            continue
                        series = category.endswith('lasts')
                        if series and mediatype not in ('tvshow', 'season', 'episode'):
                            continue
                        if not series and mediatype not in ('movie', 'video'):
                            continue
                        saved = details.setdefault(category, {}).get(ident)
                        if isinstance(saved, dict) and isinstance(saved.get('item'), dict):
                            cached_info = saved['item'].get('info')
                            if (not series and isinstance(cached_info, dict)
                                    and not _duration(cached_info) and _duration(info)):
                                cached_info['duration'] = _duration(info)
                            continue
                        localized = source.get('i18n_info') or {}
                        localized = localized if isinstance(localized, dict) else {}
                        name = (info.get('tvshowtitle') if series and mediatype != 'tvshow'
                                else _movie_title(info, localized) or info.get('tvshowtitle'))
                        known = titles.get(category, {}).get(ident)
                        if isinstance(known, str) and known.strip():
                            name = known
                        if not isinstance(name, str) or not name.strip():
                            continue
                        copied_info = copy.deepcopy(info)
                        copied_info.pop('season', None)
                        copied_info.pop('episode', None)
                        copied_info.update(title=name, mediatype='tvshow' if series else 'movie')
                        if not series and 'duration' in copied_info:
                            copied_info['duration'] = _duration(info)
                        item = {'type': 'dir' if series else 'video', 'id': ident,
                                'url': ('/FGet/' if series else '/Play/') + ident,
                                'lid': category, 'info': copied_info}
                        for field in ('art', 'i18n_art', 'unique_ids'):
                            if isinstance(source.get(field), dict):
                                item[field] = copy.deepcopy(source[field])
                        titles.setdefault(category, {}).setdefault(ident, name)
                        details[category][ident] = {'at': 0, 'item': item}
        finally:
            connection.close()
    except sqlite3.Error:
        return


def prepare_local_history(lists, titles, details):
    """Read only local SC and Kodi caches when preparing a history directory."""
    global _bookmark_cache
    _bookmark_cache = None
    try:
        import xbmcaddon
        import xbmcvfs

        profile = xbmcvfs.translatePath(xbmcaddon.Addon('plugin.video.stream-cinema').getAddonInfo('profile'))
        recover_cached_metadata(os.path.join(profile, 'simplecache.db'), lists, titles, details)
        database_dir = xbmcvfs.translatePath('special://database/')
        candidates = glob.glob(os.path.join(database_dir, 'Textures*.db'))

        def version(path):
            match = re.search(r'Textures(\d+)\.db$', path, re.IGNORECASE)
            return int(match.group(1)) if match else -1

        texture = max(candidates, key=version) if candidates else ''
        return LocalArtCache(texture, xbmcvfs.translatePath('special://thumbnails/'),
                             os.path.join(profile, 'last_seen_art'))
    except (ImportError, OSError, RuntimeError, ValueError):
        return LocalArtCache('', '')


def history_response(ids, load, list_id, title, next_title, page=0, size=20, titles=None, details=None, now=None,
                     rate_state=None, local_only=False, local_art=None):
    """Rebuild local history through supported detail routes, without legacy /Last."""
    ids = list(dict.fromkeys(str(value) for value in ids if str(value).isdigit()))
    page = max(0, int(page))
    selected = ids[page * size : (page + 1) * size]
    menu = []
    titles = titles if isinstance(titles, dict) else {}
    details = details if isinstance(details, dict) else {}
    load = guarded_loader(load, rate_state=rate_state, now=now)
    now = time.time() if now is None else now

    def unavailable(show):
        saved = details.get(show)
        if isinstance(saved, dict) and isinstance(saved.get('item'), dict):
            return copy.deepcopy(saved['item'])
        name = titles.get(show)
        if not isinstance(name, str) or not name:
            return None
        series = list_id.endswith('lasts')
        return {'type': 'dir' if series else 'video', 'id': show,
                'url': ('/FGet/' if series else '/Play/') + show, 'lid': list_id,
                'info': {'title': name, 'mediatype': 'tvshow' if series else 'movie'}}
    for show in selected:
        cached = details.get(show)
        if isinstance(cached, dict) and isinstance(cached.get('item'), dict):
            menu.append(copy.deepcopy(cached['item']))
            continue
        if local_only:
            menu.append(unavailable(show))
            continue
        try:
            response = load("/FGet/" + show)
        except Exception:
            response = None
        if not list_id.endswith("lasts") and (
            not isinstance(response, dict) or not (response.get("info") or response.get("menu"))
        ):
            try:
                response = load("/Play/" + show)
            except Exception:
                menu.append(unavailable(show))
                continue
        if not isinstance(response, dict):
            menu.append(unavailable(show))
            continue
        system = response.get("system") or {}
        if not isinstance(system, dict):
            system = {}
        if system.get("setContent") in ("seasons", "episodes"):
            seasons = response.get("menu") or []
            if not seasons:
                if list_id.endswith("lasts"):
                    menu.append(unavailable(show))
                    continue
                try:
                    response = load("/Play/" + show)
                except Exception:
                    menu.append(unavailable(show))
                    continue
                if not isinstance(response, dict):
                    menu.append(unavailable(show))
                    continue
                seasons = []
            seed = seasons[0] if seasons else None
        else:
            seed = None
        if seed:
            item = {
                key: copy.deepcopy(seed[key])
                for key in ("info", "i18n_art", "art", "cast", "unique_ids")
                if key in seed
            }
            info = item.setdefault("info", {})
            info.pop("season", None)
            info.pop("episode", None)
            info["mediatype"] = "tvshow"
            if system.get("setContent") == "episodes":
                info["title"] = info.get("tvshowtitle") or system.get("setPluginCategory") or show
            else:
                info["title"] = system.get("setPluginCategory") or info.get("tvshowtitle") or show
            item.update(type="dir", id=show, url="/FGet/" + show, lid=list_id)
        elif isinstance(response.get("info"), dict) and response.get("info"):
            seed = response["info"]
            if isinstance(seed.get("info"), dict):
                response = seed
            item = {
                key: copy.deepcopy(response[key])
                for key in ("info", "i18n_info", "i18n_art", "art", "cast", "unique_ids")
                if key in response
            }
            item.update(type="video", id=show, url="/Play/" + show, lid=list_id)
        else:
            menu.append(unavailable(show))
            continue
        item_title = (item.get('info') or {}).get('title')
        if isinstance(item_title, str) and item_title:
            titles[show] = item_title
            details[show] = {'at': now, 'item': copy.deepcopy(item)}
        menu.append(item)
    menu = [item for item in menu if item is not None]
    if local_only:
        menu = [localize_art(item, local_art) for item in menu]
    if (page + 1) * size < len(ids):
        menu.append(
            {"type": "next", "title": next_title, "action": "last", "id": list_id, "url": "/", "page": str(page + 1)}
        )
    return {
        "menu": menu,
        "system": {
            "setContent": "tvshows" if list_id.endswith("lasts") else "videos",
            "setPluginCategory": title,
            "listType": "history",
            "addSortMethods": [0],
        },
    }


def _local_records():
    """Consult the active Kodi profile once, without starting a sync or reading other profiles."""
    try:
        import xbmcvfs

        path = xbmcvfs.translatePath('special://profile/addon_data/service.sc.profilesync/state.json')
        with open(path, encoding='utf-8') as stream:
            records = json.load(stream).get('records')
        return records if isinstance(records, dict) else {}
    except (ImportError, OSError, RuntimeError, ValueError, AttributeError):
        return {}


_bookmark_cache = None


def _bookmarks(records=None):
    """Share one read across a directory or a short burst of startup lookups."""
    global _bookmark_cache
    try:
        import importlib.util
        import xbmcvfs
        from resources.lib.gui.item import get_history_item_name

        if get_history_item_name('lasts') != 'lasts':
            return {}
        root = xbmcvfs.translatePath('special://profile/')
        if _bookmark_cache and _bookmark_cache[0] == root and time.monotonic() < _bookmark_cache[1]:
            return _bookmark_cache[2]
        # Inside SC, "resources" belongs to the calling addon. Load only our
        # sibling file, keeping older standalone adapters usable without it.
        path = os.path.join(os.path.dirname(__file__), 'sc_bookmarks.py')
        spec = importlib.util.spec_from_file_location('_profile_sync_sc_bookmarks', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        result = module.read_local(
            xbmcvfs.translatePath('special://database/'),
            os.path.join(root, 'addon_data', 'plugin.video.stream-cinema'),
            os.path.join(root, 'addon_data', 'service.sc.profilesync'),
            _local_records() if records is None else records, episode_visit)
        _bookmark_cache = (root, time.monotonic() + 2, result)
        return result
    except (ImportError, OSError, RuntimeError, ValueError, AttributeError, NameError, TypeError, SyntaxError):
        return {}


def _record_time(record):
    version = record.get('v') if isinstance(record, dict) else None
    if isinstance(version, list) and version and type(version[0]) is int and 0 < version[0] < 10**15:
        return version[0] / 1000
    return 0


def _visit_time(category, ident, data, saved, records):
    """Use confirmed visits and matching progress, never a cache fill or a deletion."""
    visited = saved.get('visited') if isinstance(saved, dict) else None
    latest = visited if type(visited) in (float, int) and 0 < visited < 10**12 else 0
    member = records.get('list|%s|%s' % (category, ident))
    if isinstance(member, dict) and member.get('value') is True:
        latest = max(latest, _record_time(member))
        # Unfinished movies often have no last_played, even after syncing.
        if not category.endswith('lasts'):
            history = records.get('history|%s|-|-' % ident)
            progress = history.get('value') if isinstance(history, dict) else None
            position = progress.get('position') if isinstance(progress, dict) else None
            if type(position) in (float, int) and position > 0 and position == data.get('watched'):
                latest = max(latest, _record_time(history))
    for name, value in data.items():
        if name == 'last_played' or PLAYED_EPISODE.fullmatch(name):
            try:
                latest = max(latest, datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp())
            except (ValueError, TypeError, AttributeError, OverflowError, OSError):
                pass
    return latest


def combined_history_response(lists, load, read_item, title, next_title, page=0, size=None, titles=None, details=None, now=None,
                              rate_state=None, local_only=False, local_art=None, webshare=None):
    """Show the whole offline home list. Keep explicit paging and legacy page links."""
    ranked = []
    seen = set()
    records = _local_records() if local_only else {}
    bookmarks = _bookmarks(records) if local_only else {}
    for category, ids in lists:
        names = (titles or {}).get(category, {})
        metadata = (details or {}).get(category, {})
        for rank, raw in enumerate(ids):
            ident = str(raw)
            pair = (category, ident)
            if not ident.isdigit() or pair in seen:
                continue
            seen.add(pair)
            saved = metadata.get(ident)
            if local_only and not (isinstance(saved, dict) and isinstance(saved.get('item'), dict)):
                name = names.get(ident)
                if not isinstance(name, str) or not name.strip():
                    continue
            try:
                data = read_item(ident) or {}
            except Exception:
                data = {}
            visit = _visit_time(category, ident, data if isinstance(data, dict) else {}, saved, records)
            proof = bookmarks.get(ident)
            if proof and proof['category'] == category:
                visit = max(visit, proof['played'])
            ranked.append((visit, -rank, category, ident))
    for ident, entry in (webshare or {}).items():
        ranked.append((entry['played'] / 1000, 0, 'webshare', ident))
    ranked.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)
    page = max(0, int(page))
    if size is None:
        size = max(1, len(ranked)) if local_only and not page else 20
    menu = []
    load = guarded_loader(load, rate_state=rate_state, now=now)
    for _, _, category, ident in ranked[page * size:(page + 1) * size]:
        if category == 'webshare':
            menu.append({'type': 'webshare-history', 'file': webshare[ident]})
            continue
        row = history_response([ident], load, category, title, next_title,
                               titles=(titles or {}).get(category, {}), details=(details or {}).get(category, {}), now=now,
                               local_only=local_only, local_art=local_art)
        menu.extend(row.get('menu') or [])
    if (page + 1) * size < len(ranked):
        menu.append({'type':'next', 'title':next_title, 'action':'last',
                     'id':'last-all', 'url':'/', 'page':str(page + 1)})
    return {'menu':menu, 'system':{'setContent':'videos', 'setPluginCategory':title,
                                    'listType':'history', 'addSortMethods':[0]}}


def last_seen_item(data, read_last):
    """Keep ordinary folders intact and never resolve a playable stream."""
    if not isinstance(data, dict) or not isinstance(data.get("url"), str):
        return data
    ident = str(data.get('id', ''))
    proof = _bookmarks().get(ident) if ident.isdigit() else None
    if proof and proof['category'] != data.get('lid'):
        proof = None
    if data.get('type') != 'dir':
        info = data.get('info')
        if (proof and not proof['episode'] and data.get('type') == 'video' and data['url'] == '/Play/' + ident
                and abs(_duration(info) - proof['total']) <= 2 and not info.get('ResumeTime')):
            return dict(data, info=dict(info, ResumeTime=proof['position'], TotalTime=proof['total']))
        return data
    parts = urlsplit(data.get("url", ""))
    match = SERIES.fullmatch(parts.path)
    if parts.scheme or parts.netloc or not match:
        return data
    last = read_last(match.group(1))
    if proof and proof['episode'] and match.group(1) == ident and proof['previous'] == last:
        last = proof['episode']
    position = LAST.fullmatch(last) if isinstance(last, str) else None
    if not position:
        return data
    changed = dict(data)
    changed["resume_seasons"] = data["url"]
    changed["resume_season"] = str(int(position.group(1)))
    changed["resume_episode"] = str(int(position.group(2)))
    changed["resume_token"] = uuid.uuid4().hex
    return changed


def request_season_entry(route, args, window, now=None):
    """Queue a one-time transition after Kodi has added the seasons folder."""
    parts = urlsplit(route or '')
    show = SERIES.fullmatch(parts.path)
    season, episode, token = (args.get(key, '') for key in ('resume_season', 'resume_episode', 'resume_token'))
    if (parts.scheme or parts.netloc or parts.fragment or not show
            or not re.fullmatch(r'\d+', season) or not re.fullmatch(r'[1-9]\d*', episode)
            or not re.fullmatch(r'[0-9a-f]{32}', token)):
        return False
    consumed = 'sc.profile.browse.consumed.' + token
    if window.getProperty(consumed):
        return False
    when, latest = current_visit(show.group(1))
    if when and latest:
        season, episode = latest.split('x')
    target = urlunsplit(('', '', parts.path + '/' + str(int(season)), parts.query, ''))
    window.setProperty(consumed, '1')
    window.setProperty(SEASON_ENTRY_PROPERTY, json.dumps({
        'parent': route, 'target': target, 'id': show.group(1), 'episode': episode,
        'token': token, 'expires': (time.time() if now is None else now) + 30,
    }))
    return True


def focus_request(route, episode):
    if not isinstance(route, str) or not isinstance(episode, str) or not re.fullmatch(r"[1-9][0-9]*", episode):
        return None
    parts = urlsplit(route)
    match = SEASON.fullmatch(parts.path)
    if parts.scheme or parts.netloc or not match:
        return None
    show, season = match.groups()
    return {"route": parts.path, "item": "/Play/%s/%s/%s" % (show, season, int(episode))}


def all_seasons(route):
    parts = urlsplit(route)
    match = SEASON.fullmatch(parts.path)
    if parts.scheme or parts.netloc or not match:
        return ""
    return urlunsplit(("", "", "/FGet/" + match.group(1), parts.query, ""))


def request_focus(route, episode):
    import xbmcgui  # Imported only in Kodi; all routing decisions remain independently testable.

    request = current_focus(route, episode)
    if request:
        request["expires"] = time.time() + 15
        xbmcgui.Window(10000).setProperty(FOCUS_PROPERTY, json.dumps(request))
