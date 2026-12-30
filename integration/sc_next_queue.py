"""Prepare one ordinary, automatically chosen episode without starting a player."""

import hashlib
import http.client
import json
import re
import threading
from urllib.parse import urlencode

_ROUTE = re.compile(r'/Play/[A-Za-z0-9_-]+/\d+/[1-9]\d*')
_RESOLVE = re.compile(r'/ws2/[\w.-]+/[\w.-]+')
_lock = threading.Lock()


def _key(route, stream, prefs, account):
    if (not account or not _ROUTE.fullmatch(route or '') or not stream
            or stream.get('provider') != 'kraska' or not stream.get('sid')
            or not stream.get('size') or not _RESOLVE.fullmatch(stream.get('url') or '')):
        return ''
    filename = (stream.get('stream_info') or {}).get('filename') or stream.get('filename')
    if not filename:
        return ''
    identity = [route, str(stream['sid']), str(stream['size']), filename, prefs, account]
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def _prefs():
    from resources.lib.gui import home_win
    from resources.lib.constants import SC
    return json.loads(home_win.getProperty(SC.STREAM_FILTER_PREFS) or '{}')


def use_key(params, stream):
    """Only a real, guarded Up Next callback can use a prepared session."""
    try:
        if (params.get('sc_next_resume') == '1' and
                re.fullmatch('[a-f0-9]{32}', str(params.get('sc_next_token') or '')) and
                not any(k in params for k in ('force_select_stream', 'download'))):
            from resources.lib.kodiutils import get_setting
            return _key(params.get('url'), stream, _prefs(), get_setting('system.auth_token'))
    except Exception:
        pass
    return ''


def _due(position, duration, offset):
    if not 0 < position < duration:
        return False
    target = float(offset or duration)
    if not 0 < target < duration:
        target = duration
    return 5 <= target - position <= 32


def _allowed(player, context):
    import xbmc
    return (player._active_playback_context == context
            and player.win.getProperty('SC.play_item') == context
            and player.isPlayingVideo1() and xbmc.getCondVisibility('Player.Playing')
            and not xbmc.getCondVisibility('Player.Caching')
            and int(xbmc.getInfoLabel('Player.CacheLevel') or 0) >= 70)


def tick(player):
    plan = getattr(player, '_next_plan', None)
    if not plan:
        return
    try:
        context, route, offset = plan
        if not context or player._active_playback_context != context:
            player._next_plan = None
            return
        if not _due(player.current_time, player.total_time, offset) or not _allowed(player, context):
            return
        player._next_plan = None
        threading.Thread(target=_worker, args=(player, context, route),
                         name='SC next episode', daemon=True).start()
    except Exception:
        player._next_plan = None


def _catalog(path, prefs, token):
    # Reuse the provider's locale and parental filters, without login, prompts,
    # UI state, cache writes or any playback/history callbacks.
    import requests
    from resources.lib.api.sc import Sc
    params, url = Sc.prepare(prefs, path)
    headers = Sc.headers(token=False)
    headers['X-AUTH-TOKEN'] = token
    with requests.get(url, params=params, headers=headers, timeout=(2, 4),
                      allow_redirects=False) as response:
        if response.status_code == 200:
            return response.json()
    return {}


def _worker(player, context, route):
    if not _lock.acquire(blocking=False):
        return
    try:
        import xbmc
        from resources.lib.kodiutils import get_setting, get_setting_as_bool
        from resources.lib.gui.item import SCPlayItem
        from resources.lib.api.sc import Sc
        from resources.lib.api.kraska import getKraInstance

        if (not _ROUTE.fullmatch(route) or not get_setting_as_bool('stream.autoselect')
                or not xbmc.getCondVisibility('System.HasAddon(service.upnext)')
                or Sc.parental_control_is_active() or not _allowed(player, context)):
            return
        port = int(player.win.getProperty('sc.helper.port'))
        if player.win.getProperty('SC.next_buffer.port') != str(port):
            return
        account = get_setting('system.auth_token')
        token = getKraInstance().get_token()
        if not account or account == 'None' or not token:
            return
        candidate = _catalog(route, None, account)
        streams = candidate.get('strms')
        if not isinstance(streams, list) or not streams or not _allowed(player, context):
            return
        chosen = SCPlayItem.preview_stream(streams, candidate.get('info'))
        prefs = _prefs()
        key = _key(route, chosen, prefs, account)
        if not key:
            return
        data = _catalog(chosen['url'], prefs, account)
        version = 'v{}'.format(data.get('version'))
        if not data.get(version) or not _allowed(player, context):
            return
        params = {'ident': version + ':' + str(data[version]), 'token': token}
        server = get_setting('stream.adv.speedtest.best_server')
        if server:
            params['server'] = server
        if (get_setting('system.auth_token') != account or not get_setting_as_bool('stream.autoselect')
                or Sc.parental_control_is_active()):
            return
        con = http.client.HTTPConnection('127.0.0.1', port, timeout=7)
        try:
            con.request('GET', '/play?' + urlencode(params),
                        headers={'X-SC-Next-Prepare': key, 'Connection': 'close'})
            with con.getresponse() as res:
                res.read(8192)
        finally:
            con.close()
    except Exception:
        # Never log a provider response, URL, credential or exception text.
        pass
    finally:
        _lock.release()
