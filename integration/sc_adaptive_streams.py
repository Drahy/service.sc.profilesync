"""Bandwidth-aware automatic selection and one guarded Kra rendition change."""


class SCAdaptive:
    """Installed in gui/item.py so the resolver and service use identical rules."""

    @staticmethod
    def number(value):
        try:
            return max(0, int(value))
        except (ValueError, TypeError, OverflowError):
            return 0

    @staticmethod
    def language(code):
        key = str(code or '').strip().lower().replace('_', '-').split('-')[0]
        return 'cz' if key in ('cs', 'cz', 'ces', 'cze') else key

    @classmethod
    def choose(cls, streams, scores, winner, languages, measured, limit, source=None):
        """Use the existing ranking inside the preferred language and bandwidth."""
        languages = [cls.language(code) for code in languages if code]

        def preference(stream):
            tags = {cls.language(tag) for tag in stream.get('linfo') or ()}
            return next((code for code in languages if code in tags), None)

        current = streams[winner] if source is None else source
        wanted = preference(current)
        default = winner if source is None else None
        if not wanted or current.get('provider') != 'kraska':
            return default
        budget = cls.number(measured) * 4 // 5
        cap = cls.number(limit)
        if 0 < cap < 100:
            budget = min(budget or cap * 1000000, cap * 1000000)
        rate = cls.number(current.get('bitrate'))
        if source is None and (not budget or rate <= budget):
            return winner
        if source is not None:
            # A stale fast speed test must not select another equally heavy file.
            if wanted != 'cz' or not rate:
                return None
            budget = min(budget or rate, rate * 7 // 10)
        lightest = None
        for index, score in scores.items():
            stream = streams[index]
            cost = cls.number(stream.get('bitrate'))
            if (score < 0 or stream.get('provider') != 'kraska' or not cost
                    or preference(stream) != wanted):
                continue
            if source is not None and not cls.compatible(source, stream):
                continue
            if cost <= budget:
                return index
            if source is None and cost < rate:
                lightest, rate = index, cost
        return lightest if lightest is not None else default

    @classmethod
    def compatible(cls, old, new):
        """Exclude different cuts, PAL speed-ups and uncertain audio metadata."""
        import re
        if (not old.get('sid') or not new.get('sid') or str(old['sid']) == str(new['sid'])
                or not re.fullmatch(r'/ws2/[\w.-]+/[\w.-]+', new.get('url') or '')):
            return False
        try:
            original, candidate = old['stream_info'], new['stream_info']
            duration = int(original['video']['duration'])
            difference = abs(int(candidate['video']['duration']) - duration)
            fps = float(original['fps'])
            return (duration > 0 and difference <= min(10, duration * .005)
                    and fps > 0 and abs(float(candidate['fps']) - fps) < .05
                    and str(candidate.get('filename') or new.get('filename')).lower().endswith('.mkv')
                    and any(cls.language(lang) == 'cz' for _, _, lang in candidate['streams']))
        except (KeyError, ValueError, TypeError, OverflowError):
            return False

    @staticmethod
    def route_matches(route, metadata):
        import re
        match = re.fullmatch(r'/Play/([A-Za-z0-9_-]+)(?:/(\d+)/([1-9]\d*))?', route or '')
        if not match:
            return False
        key, season, episode = match.groups()
        info = metadata.get('info') or {}
        ids = metadata.get('unique_ids') or info.get('unique_ids') or {}
        if str(ids.get('sc') or metadata.get('id')) != key:
            return False
        if season is None:
            return info.get('mediatype') == 'movie' and info.get('episode') is None
        return (info.get('mediatype') == 'episode' and str(info.get('season')) == season
                and str(info.get('episode')) == episode)

    @staticmethod
    def handle(url, port):
        import re
        from urllib.parse import urlsplit
        parsed = urlsplit(url)
        if (parsed.scheme == 'http' and parsed.netloc == '127.0.0.1:' + str(port)
                and re.fullmatch(r'/stream/[\w.-]+', parsed.path)
                and not parsed.query and not parsed.fragment):
            return parsed.path[8:]
        return ''

    @classmethod
    def arm(cls, win, url, automatic):
        try:
            handle = cls.handle(url, win.getProperty('sc.helper.port')) if automatic else ''
            win.setProperty('SC.adaptive.automatic', handle)
            win.clearProperty('SC.adaptive.edge')
        except Exception:
            pass

    def __init__(self, handle, context):
        self.session = handle
        self.context = context
        self.edge = ''
        self.done = False
        self.reset()

    def reset(self):
        self.previous = self.since = self.first = None

    def stalled(self, now, position, caching, fill):
        """Require two distinct stops or one long stop with no progress."""
        prior = self.previous
        self.previous = (now, position)
        if not prior:
            return False
        elapsed, advance = now - prior[0], position - prior[1]
        if elapsed <= 0 or elapsed > 3 or advance < -.1 or advance > elapsed + 1.5:
            self.reset()
            return False
        if self.first is not None and now - self.first > 60:
            self.first = None
        if advance > elapsed * .3 or not (caching or 0 <= fill <= 3):
            self.since = None
            return False
        if self.since is None:
            self.since = prior[0]
        if now - self.since < 1.5:
            return False
        if self.first is None:
            self.first = self.since
        return self.first != self.since or now - self.since >= 6

    def active(self, player):
        import json
        import xbmc
        win = player.win
        if (player._active_playback_context != self.context or not player.isPlayingVideo1()
                or win.getProperty('SC.play_item') != self.context
                or win.getProperty('SC.adaptive.automatic') != self.session
                or win.getProperty('SC.adaptive.edge') != self.edge
                or xbmc.getCondVisibility('Player.Paused | Player.Seeking | Player.HasPerformedSeek(5) | '
                                          'Player.Forwarding | Player.Rewinding | Player.IsTempo')
                or not 12 <= player.getTime() < player.getTotalTime() - 75):
            return False
        playing = player.getPlayingFile()
        proxy = json.loads(win.getProperty('SC.helper.proxy_session') or '{}')
        return (proxy.get('session_id') == self.session
                and (self.handle(playing, win.getProperty('sc.helper.port')) == self.session
                     or playing.startswith('plugin://plugin.video.stream-cinema/')))

    @classmethod
    def tick(cls, player):
        import json
        import time
        import threading
        import xbmc
        try:
            win = player.win
            raw = win.getProperty('SC.adaptive.edge')
            if not raw:
                return
            state = getattr(player, '_adaptive_state', None)
            if state is None or state.context != player._active_playback_context:
                handle = win.getProperty('SC.adaptive.automatic')
                if not handle:
                    return
                state = player._adaptive_state = cls(handle, player._active_playback_context)
            if state.done:
                return
            now = time.monotonic()
            if state.edge != raw:
                handle, server, stamp = json.loads(raw)
                if handle != state.session or server not in ('b01', 'l01'):
                    return
                state.edge, state.server, state.after = raw, server, stamp + 5
                state.reset()
            if now < state.after or not state.active(player):
                state.reset()
                return
            fill = xbmc.getInfoLabel('Player.CacheLevel').strip().rstrip('%')
            if state.stalled(now, player.current_time, xbmc.getCondVisibility('Player.Caching'),
                             int(fill) if fill.isdecimal() else -1):
                state.done = True
                threading.Thread(target=state.recover, args=(player,),
                                 name='SC lower bitrate', daemon=True).start()
        except Exception:
            return  # An optional monitor must never block progress checkpoints.

    @staticmethod
    def catalog(path, params, account):
        import requests
        from resources.lib.api.sc import Sc
        query, url = Sc.prepare(params, path)
        headers = Sc.headers(token=False)
        headers['X-AUTH-TOKEN'] = account
        with requests.get(url, params=query, headers=headers, allow_redirects=False,
                          timeout=(2, 4)) as res:
            return res.json() if res.status_code == 200 else {}

    @staticmethod
    def proxy(port, ident, token, server):
        from http.client import HTTPConnection
        from urllib.parse import urlencode
        import json
        con = HTTPConnection('127.0.0.1', int(port), timeout=7)
        try:
            query = urlencode(dict(ident=ident, token=token, server=server))
            con.request('GET', '/play?' + query, headers={'Connection': 'close'})
            with con.getresponse() as res:
                return json.loads(res.read(8192)).get('url') if res.status == 200 else None
        finally:
            con.close()

    @classmethod
    def czech_mkv(cls, data):
        """Only accept a Czech audio track, never a subtitle or a filename match."""
        def integer(index, tag=False):
            width = 9 - data[index].bit_length()
            end = index + width
            if width > (4 if tag else 8) or end > len(data):
                raise ValueError()
            number = int.from_bytes(data[index:end], 'big')
            return (number if tag else number ^ (1 << (7 * width))), end

        def elements(index, limit):
            while index < min(limit, len(data)):
                kind, index = integer(index, True)
                size, begin = integer(index)
                index = begin + size
                if index > limit:
                    raise ValueError()
                yield kind, begin, index

        try:
            if not data.startswith(b'\x1a\x45\xdf\xa3'):
                return False
            for kind, a, b in elements(0, 1 << 60):
                if kind != 0x18538067:  # Segment
                    continue
                for tag, start, end in elements(a, b):
                    if tag != 0x1654ae6b or end > len(data):  # Tracks
                        continue
                    for entry, left, right in elements(start, end):
                        if entry != 0xae:
                            continue
                        fields = {k: data[i:j] for k, i, j in elements(left, right)
                                  if k in (0x83, 0x22b59c, 0x22b59d)}
                        code = fields.get(0x22b59d, fields.get(0x22b59c, b''))
                        if (int.from_bytes(fields.get(0x83, b''), 'big') == 2
                                and cls.language(code.rstrip(b'\0').decode('ascii')) == 'cz'):
                            return True
                    return False
        except (ValueError, IndexError):
            return False
        return False

    @classmethod
    def probe(cls, port, handle):
        from http.client import HTTPConnection
        con = HTTPConnection('127.0.0.1', int(port), timeout=6)
        try:
            con.request('GET', '/stream/' + handle,
                        headers={'Range': 'bytes=0-131071', 'Connection': 'close'})
            with con.getresponse() as res:
                return (res.status == 206 and res.getheader('Content-Range', '').startswith('bytes 0-')
                        and cls.czech_mkv(res.read(131072)))
        finally:
            con.close()

    @staticmethod
    def czech_audio():
        from resources.lib.kodiutils import jsonrpc
        props = jsonrpc(method='Player.GetProperties', params={
            'playerid': 1, 'properties': ['currentaudiostream', 'subtitleenabled']})['result']
        return (not props['subtitleenabled']
                and SCAdaptive.language(props['currentaudiostream']['language']) == 'cz')

    def recover(self, player):
        import json
        import xbmc
        from resources.lib.api.kraska import getKraInstance
        from resources.lib.api.sc import Sc
        from resources.lib.common.stream_metadata import apply_local_proxy_metadata
        from resources.lib.constants import SC
        from resources.lib.gui.item import SCPlayItem
        from resources.lib.kodiutils import get_setting, get_setting_as_bool
        try:
            win = player.win
            data = json.loads(self.context)
            old = data['strms']
            route = old['play_url']
            port = win.getProperty('sc.helper.port')
            account = get_setting('system.auth_token')
            kr = getKraInstance()
            token = kr.get_token()
            filters = win.getProperty(SC.STREAM_FILTER_PREFS)

            def valid():
                return (self.active(player) and not xbmc.Monitor().abortRequested()
                        and get_setting_as_bool('stream.autoselect') and not Sc.parental_control_is_active()
                        and win.getProperty('sc.helper.port') == port
                        and win.getProperty(SC.STREAM_FILTER_PREFS) == filters
                        and get_setting('system.auth_token') == account and kr.get_token() == token
                        and self.czech_audio())

            if (not account or account == 'None' or not token or token == 'False'
                    or not self.route_matches(route, data['info']) or not valid()):
                return
            fresh = self.catalog(route, None, account)
            if not self.route_matches(route, fresh['info']) or not valid():
                return
            # Reuse the resolver's current filters without invoking UI, history or a speed test.
            candidate = SCPlayItem(fresh, resolve=False)
            candidate.params = {}
            candidate.streams = list(fresh['strms'])
            candidate._adaptive_source = old
            candidate._select_automatic()
            new = candidate.selected
            if not new or not self.compatible(old, new):
                return
            meta = self.catalog(new['url'], json.loads(filters or '{}'), account)
            version = 'v{}'.format(meta.get('version'))
            if not meta.get(version) or not valid():
                return
            ident = version + ':' + str(meta[version])
            url = self.proxy(port, ident, token, self.server)
            handle = self.handle(url, port) if url else ''
            if (not handle or handle == self.session or not valid()
                    or not self.probe(port, handle) or not valid()):
                return
            item = candidate.item
            item.setPath(url)
            apply_local_proxy_metadata(item, url, new['stream_info'].get('filename') or new.get('filename'))
            new['stream_url'] = new['url']
            new.update({k: v for k, v in data['info'].items() if k != 'url'})
            new['play_url'] = route
            data['strms'] = new
            context = json.dumps(data)
            selected = json.dumps(new)
            if not valid():
                return
            self.handoff(player, item, url, kr, ident, context, selected, SC.SELECTED_ITEM)
        except Exception:
            xbmc.log('Stream Cinema: lower bitrate unavailable', xbmc.LOGINFO)

    def handoff(self, player, item, url, kr, ident, context, selected, selected_key):
        import xbmc
        win = player.win
        keys = ('SC.play_item', selected_key, 'SC.helper.proxy_session')
        previous = [win.getProperty(key) for key in keys]
        if not self.active(player):
            return
        position = player.getTime()
        item.setProperty('StartOffset', '%.3f' % position)
        item.getVideoInfoTag().setResumePoint(position, player.getTotalTime())
        if not self.active(player):
            return
        try:
            kr._remember_proxy_session(url, ident, self.server)
            win.setProperty(selected_key, selected)
            win.setProperty('SC.play_item', context)
            player.play(url, item)
        except Exception:
            if win.getProperty('SC.play_item') in (self.context, context):
                for key, value in zip(keys, previous):
                    win.setProperty(key, value)
            raise
        self.arm(win, '', False)
        xbmc.log('Stream Cinema: requested a lower bitrate at the current position', xbmc.LOGINFO)
