"""Switch a buffering Kra stream at a verified byte boundary."""

import json
import re
import time
from collections import deque
from enum import Enum
from http.client import HTTPException
from urllib.parse import urlsplit


OTHER_EDGE = {'b01': 'l01', 'l01': 'b01'}
OVERLAP = 4096
PROBE_BYTES = 256 * 1024
TRANSFER_ERRORS = (OSError, HTTPException, ValueError)
RETRY_DELAYS = (20, 60)


def _signal_edge(handle, server):
    """Let Stream Cinema watch this handle for *new* stalls after a server check."""
    try:
        import xbmcgui
        win = xbmcgui.Window(10000)
        if win.getProperty('SC.adaptive.automatic') == handle:
            win.setProperty('SC.adaptive.edge', json.dumps([handle, server, time.monotonic()]))
    except Exception:
        pass  # The optional observer must never affect the byte stream.


class _TemporaryFailure(Enum):
    SLOW = 'too slow'
    UNAVAILABLE = 'unavailable'


def _record_failure(entry, failure, now, log):
    """Keep the original stream and share retry limits across its ranges."""
    retries = getattr(entry, 'failover_retries', 0)
    if isinstance(failure, _TemporaryFailure) and retries < len(RETRY_DELAYS):
        delay = RETRY_DELAYS[retries]
        entry.failover_after = now + delay
        entry.failover_retries = retries + 1
        if log is not None:
            log(f'Kra alternate {failure.value}. Check for further stalls after {delay}s')
        return
    entry.failover_done = True
    if log is not None:
        reason = 'could not be verified' if failure is None else f'{failure.value} after retries'
        log(f'Kra alternate {reason}. Keeping the current server for this stream')


def kodi_playback_state(handle):
    """Return buffering, duration and cache fill for the active Kra item."""
    import xbmc
    import xbmcgui

    player = xbmc.Player()
    if not player.isPlayingVideo():
        return None
    blocked = ('Player.Paused | Player.Seeking | Player.HasPerformedSeek(5) | '
               'Player.Forwarding | Player.Rewinding | Player.IsTempo')
    if xbmc.getCondVisibility(blocked):
        return None
    try:
        playing = urlsplit(player.getPlayingFile())
        if (playing.scheme, playing.netloc) == ('plugin', 'plugin.video.stream-cinema'):
            raw = xbmcgui.Window(10000).getProperty('SC.helper.proxy_session')
            if not raw or json.loads(raw).get('session_id') != handle:
                return None
        elif playing.hostname != '127.0.0.1' or playing.path != '/stream/' + handle:
            return None
        duration = player.getTotalTime()
        if duration <= 0 or duration - player.getTime() <= 15:
            return None
        fill = xbmc.getInfoLabel('Player.CacheLevel').strip().rstrip('%')
        return xbmc.getCondVisibility('Player.Caching'), duration, int(fill) if fill.isdecimal() else None
    except (RuntimeError, ValueError, AttributeError):
        return None  # The player or its stream can change during an upstream read.


def remember_server(previous, recovered):
    """Respect a newer selection and leave the normal speed test schedule intact."""
    import xbmcaddon

    addon = xbmcaddon.Addon('plugin.video.stream-cinema')
    key = 'stream.adv.speedtest.best_server'
    if addon.getSetting(key) != previous:
        return False
    addon.setSetting(key, recovered)
    return addon.getSetting(key) == recovered


def _bounds(response):
    if response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
        return None
    status = response.getcode() if hasattr(response, 'getcode') else getattr(response, 'status', None)
    length = response.headers.get('Content-Length', '')
    if status == 200 and length.isascii() and length.isdecimal() and int(length) > 0:
        return 0, int(length) - 1, int(length)
    if status == 206:
        match = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', response.headers.get('Content-Range', ''))
        if match:
            start, end, size = map(int, match.groups())
            if 0 <= start <= end < size and length == str(end - start + 1):
                return start, end, size
    return None


class _StreamReader:
    """Keep the original HTTP response headers and read from either origin."""

    def __init__(self, response, bounds, playback_state, switch, clock, entry):
        self._initial = self._current = response
        self._position, self._end, self._size = bounds
        self._playback_state = playback_state
        self._switch = switch
        self._clock = clock
        self._entry = entry
        self._next_sample = clock() + (2 if self._position == 0 else 6)
        self._buffering = deque(maxlen=3)
        self._low_since = None
        self._confirm = None
        self._tail = b''
        self._pending = b''

    def __getattr__(self, name):
        # Stop must shut down whichever upstream socket is currently in use.
        return getattr(self._current if name == 'fp' else self._initial, name)

    def close(self):
        self._current.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def readinto(self, target):
        data = self.read(len(target))
        target[:len(data)] = data
        return len(data)

    def _prefetched(self, amount):
        if amount is None or amount < 0:
            data, self._pending = self._pending, b''
            return data + self._current.read(amount)
        data, self._pending = self._pending[:amount], self._pending[amount:]
        return data

    def read(self, amount=-1):
        if self._pending:
            return self._prefetched(amount)
        error = None
        try:
            data = self._current.read(amount)
        except TRANSFER_ERRORS as failure:
            data, error = b'', failure
        if amount != 0 and not getattr(self._entry, 'failover_done', False):
            self._position += len(data)
            self._tail = (self._tail + data[-OVERLAP:])[-OVERLAP:]
            self._consider_switch(not data)
            if not data and self._pending:
                return self._prefetched(amount)
        elif self._confirm and data:
            self._check_recovery()
        if error is not None:
            raise error
        return data

    def _reset_samples(self):
        self._buffering.clear()
        self._low_since = None

    def _consider_switch(self, interrupted):
        now = self._clock()
        # A concurrent range may have tried the other server. Require fresh
        # evidence after its cooldown, still tracking every byte in read().
        retry_at = getattr(self._entry, 'failover_after', 0)
        if retry_at > self._next_sample:
            self._next_sample = retry_at
            self._reset_samples()
        if (now < self._next_sample or len(self._tail) < OVERLAP
                or self._end - self._position < PROBE_BYTES):
            return
        self._next_sample = now + 1
        state = self._playback_state()
        if state is None:
            self._reset_samples()
            return
        buffering, duration, fill = state
        minimum_speed = self._size / duration
        # A low reading alone is normal on start or when playing low-bitrate scenes.
        starved = False
        if fill is None or fill > 3:
            self._low_since = None
        elif self._low_since is None:
            self._low_since = now, self._position
        else:
            since, start = self._low_since
            elapsed = now - since
            if elapsed >= 4:
                starved = self._position - start < minimum_speed * .85 * elapsed
                self._low_since = now, self._position
        while self._buffering and now - self._buffering[0] > 35:
            self._buffering.popleft()
        if buffering:
            self._buffering.append(now)
        # Catch both a continuous pause and brief stalls recurring ~15 s apart.
        stalled = buffering and (interrupted or len(self._buffering) >= 3
                                 or now - self._buffering[0] >= 5)
        if not stalled and not starved:
            return
        self._reset_samples()
        replacement = self._switch(self._position - len(self._tail), self._end, self._size,
                                   self._tail, minimum_speed)
        if replacement is not None:
            previous = self._current
            self._current, self._pending, self._confirm = replacement
            self._healthy_since = None
            self._confirm_until = self._clock() + 45
            try:
                previous.close()
            except OSError:
                pass

    def _check_recovery(self):
        # A fast probe is not evidence that the new server can sustain playback.
        now = self._clock()
        if now < self._next_sample:
            return
        self._next_sample = now + 1
        state = self._playback_state() if now <= self._confirm_until else None
        if state is None:
            self._confirm = None
        elif state[0] or state[2] is None or state[2] < 20:
            self._healthy_since = None
        elif self._healthy_since is None:
            self._healthy_since = now
        elif now - self._healthy_since >= 5:
            confirm, self._confirm = self._confirm, None
            confirm()


def install_server_failover(server, get_token, log=None, playback_state=kodi_playback_state,
                            clock=time.monotonic, remember=remember_server):
    """Use the wake registry to resolve the same item on a second Kra server."""
    original = server.RequestHandlerClass
    registry = getattr(original, '_sc_stream_registry', None)
    if registry is None or getattr(original, '_sc_server_failover', False):
        return
    upstream = '_open_upstream_with_fallback' if hasattr(original, '_open_upstream_with_fallback') else '_ouf'
    if not hasattr(original, upstream):
        return

    class FailoverHandler(original):
        _sc_server_failover = True

        def _with_failover(self, session, headers):
            opener = getattr(super(), upstream)
            response = opener(session, headers)
            path = urlsplit(self.path).path
            if response is None or self.command != 'GET' or not path.startswith('/stream/'):
                return response
            handle = path[len('/stream/'):]
            entry = registry.get(handle)
            if entry is None or entry.server not in OTHER_EDGE:
                return response
            bounds = _bounds(response)
            if bounds is None:
                return response

            def active():
                if getattr(self, '_sc_cancelled', False):
                    return None
                return playback_state(handle)

            def switch(start, end, size, overlap, minimum_speed):
                # All ranges share one retry budget and at most one switch.
                if not entry.lock.acquire(blocking=False):
                    return None
                try:
                    if (getattr(entry, 'failover_done', False) or clock() < getattr(entry, 'failover_after', 0)
                            or active() is None or self.session_manager.get(handle) is not session):
                        return None
                    result = self._alternate(entry, handle, session, opener, headers, active,
                                             (start, end, size), overlap, minimum_speed)
                    if isinstance(result, tuple):
                        entry.failover_done = True
                        _signal_edge(handle, entry.server)
                        return result
                    if active() is not None and self.session_manager.get(handle) is session:
                        _record_failure(entry, result, clock(), log)
                        _signal_edge(handle, entry.server)
                    return None
                finally:
                    entry.lock.release()

            return _StreamReader(response, bounds, active, switch, clock, entry)

        def _alternate(self, entry, handle, old_session, opener, headers, active, bounds,
                       overlap, minimum_speed):
            token = get_token()
            if not token or token == 'False':
                return None
            previous = entry.server
            alternate = OTHER_EDGE[previous]
            manager = self.session_manager
            candidate_handle = candidate = response = None
            switched = False
            try:
                with manager._lock:
                    existing = frozenset(manager._sessions)
                payload = self._resolve_again(entry, token, alternate)
                route = urlsplit(payload.get('url', ''))
                if (route.scheme != 'http' or route.hostname != '127.0.0.1'
                        or route.port != self.server.server_address[1] or not route.path.startswith('/stream/')):
                    return None
                candidate_handle = route.path[len('/stream/'):]
                if candidate_handle in existing or not candidate_handle or '/' in candidate_handle:
                    return None
                candidate = manager.get(candidate_handle)
                if candidate is None or candidate is old_session or active() is None:
                    return None
                start, end, _ = bounds
                range_headers = {k: v for k, v in headers.items() if k.lower() not in ('range', 'accept-encoding')}
                range_headers.update({'Range': f'bytes={start}-{end}', 'Accept-Encoding': 'identity'})
                response = opener(candidate, range_headers)
                if response is None:
                    return _TemporaryFailure.UNAVAILABLE
                if _bounds(response) != bounds:
                    return None
                begin = clock()
                probe = response.read(PROBE_BYTES)
                rate = len(probe) / max(clock() - begin, .001)
                if len(probe) != PROBE_BYTES or not probe.startswith(overlap) or active() is None:
                    return None
                if rate < minimum_speed * 1.15:
                    return _TemporaryFailure.SLOW
                with manager._lock:
                    if (manager._sessions.get(handle) is not old_session
                            or getattr(self, '_sc_cancelled', False)):
                        return None
                    candidate.session_id = handle
                    manager._sessions[handle] = candidate
                    entry.server = alternate
                    switched = True
                if log is not None:
                    log(f'Continued buffered playback on Kra server {alternate} at the same byte position')

                def confirm():
                    try:
                        if (manager.get(handle) is candidate and active() is not None
                                and remember(previous, alternate) and log is not None):
                            log(f'Kept recovered Kra server {alternate} for subsequent playback')
                    except (ImportError, RuntimeError, OSError, TypeError, ValueError, AttributeError):
                        pass  # Saving a preference must never terminate a working stream.

                return response, probe[len(overlap):], confirm
            except (OSError, HTTPException):
                return _TemporaryFailure.UNAVAILABLE
            except (ValueError, TypeError, AttributeError):
                return None
            finally:
                if candidate is not None:
                    with manager._lock:
                        if manager._sessions.get(candidate_handle) is candidate:
                            manager._sessions.pop(candidate_handle)
                if response is not None and not switched:
                    response.close()

    setattr(FailoverHandler, upstream, FailoverHandler._with_failover)
    server.RequestHandlerClass = FailoverHandler
    if log is not None:
        log('Kra server failover is available for sustained buffering with limited retries')
