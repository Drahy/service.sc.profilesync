"""Short-lived, raw Matroska ranges for one upcoming Stream Cinema episode."""

import hashlib
import http.client
import io
import re
import threading
import time
from email.message import Message
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

PREFIX = 2 * 1024 * 1024
TAIL = 256 * 1024
OVERLAP = 4096
MAX_AGE = 90


class _Response:
    """Preserve the client's absolute HTTP range while splicing a verified suffix."""

    def __init__(self, data, start, end, size, partial, mime, source=None):
        self._data = io.BytesIO(data)
        self._source = source
        self.status = self.code = 206 if partial else 200
        self.headers = Message()
        self.headers['Content-Length'] = str(end - start + 1)
        self.headers['Accept-Ranges'] = 'bytes'
        self.headers['Content-Type'] = mime or 'video/x-matroska'
        if partial:
            self.headers['Content-Range'] = f'bytes {start}-{end}/{size}'

    def getcode(self):
        return self.status

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def info(self):
        return self.headers

    @property
    def fp(self):
        return getattr(self._source, 'fp', None)

    def read(self, n=-1):
        block = self._data.read(n)
        if self._source is None or (n is not None and len(block) == n):
            return block
        if n is None or n < 0:
            return block + self._source.read()
        return block + self._source.read(n - len(block))

    def readinto(self, target):
        data = self.read(len(target))
        target[:len(data)] = data
        return len(data)

    def close(self):
        self._data.close()
        if self._source is not None:
            self._source.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def _serve(cache, session, headers, opener, bounds, log):
    # Only the standard, unencoded GETs that the helper normally forwards.
    requested = next((v for k, v in headers.items() if k.lower() == 'range'), None)
    if any(k.lower() in ('if-range', 'if-match', 'if-none-match') for k in headers):
        return None
    size, head, tail = cache.size, cache.head, cache.tail
    if requested is None:
        start, end = 0, size - 1
    else:
        match = re.fullmatch(r'bytes=(\d{1,18})-(\d{0,18})', requested)
        if not match:
            return None
        start, end = int(match[1]), int(match[2] or size - 1)
    if not 0 <= start <= end < size:
        return None
    if end < len(head):
        return _Response(head[start:end + 1], start, end, size, True, cache.mime)
    if start >= size - len(tail):
        i = start - (size - len(tail))
        log('Up Next index served from memory')
        return _Response(tail[i:i + end - start + 1], start, end, size, True, cache.mime)
    if start >= len(head) - OVERLAP or end != size - 1:
        return None
    join = len(head) - OVERLAP
    rest = {k: v for k, v in headers.items() if k.lower() != 'range'}
    rest['Range'] = f'bytes={join}-'
    response = opener(session, rest)
    if response is None:
        return None
    try:
        # Never combine data from different editions or a server ignoring Range.
        if bounds(response) != (join, end, size) or response.read(OVERLAP) != head[-OVERLAP:]:
            return None
        combined = _Response(head[start:], start, end, size, requested is not None,
                             cache.mime, response)
        response = None
        log('Up Next prefix verified and joined to the live stream')
        return combined
    finally:
        if response is not None:
            response.close()


def _fetch(port, path, start, end, bounds, allowed):
    # Use the helper's existing authorized stream path. No external URL, redirect
    # or unbounded response is accepted. Check playback health between chunks.
    con = http.client.HTTPConnection('127.0.0.1', port, timeout=4)
    try:
        con.request('GET', path, headers={'Range': f'bytes={start}-{end}',
                                         'Accept-Encoding': 'identity', 'Connection': 'close'})
        with con.getresponse() as r:
            span = bounds(r)
            if not span or span[:2] != (start, end) or r.status != 206:
                raise ValueError('invalid range')
            chunks = bytearray()
            while len(chunks) < end - start + 1:
                if not allowed():
                    raise ValueError('previous episode needs the connection')
                b = r.read(min(262144, end - start + 1 - len(chunks)))
                if not b:
                    raise ValueError('incomplete range')
                chunks.extend(b)
            return bytes(chunks), span[2], r.headers.get('Content-Type')
    finally:
        con.close()


def _key(headers, parsed, name):
    marker = headers.get(name, '')
    if not re.fullmatch('[a-f0-9]{64}', marker):
        return None
    args = parse_qs(parsed.query)
    if 'sc_wake' in args or not args.get('token') or not args.get('ident'):
        return None
    fields = [marker, args['token'][0], args.get('server', [''])[0]]
    return hashlib.sha256(repr(fields).encode()).digest()


def _healthy():
    import xbmc
    return (xbmc.getCondVisibility('Player.Playing') and
            not xbmc.getCondVisibility('Player.Caching') and
            int(xbmc.getInfoLabel('Player.CacheLevel') or 0) >= 55)


def install_next_buffer(server, log=None, healthy=_healthy, clock=time.monotonic):
    from server_failover import _bounds

    original = server.RequestHandlerClass
    if getattr(original, '_sc_next_buffer', False):
        return
    play = '_handle_play' if hasattr(original, '_handle_play') else '_hp'
    send = '_send_json' if hasattr(original, '_send_json') else '_sj'
    upstream = '_open_upstream_with_fallback' if hasattr(original, '_open_upstream_with_fallback') else '_ouf'
    if not all(hasattr(original, method) for method in (play, send, upstream)):
        return
    slot = SimpleNamespace(ready=None, active=None, expiry=None, closed=False)
    lock = threading.Lock()
    preparing = threading.Lock()

    def note(message):
        if log:
            log(message)

    def clear(expected=None):
        with lock:
            if expected is not None and slot.expiry is not expected:
                return
            if expected is None:
                slot.closed = True
            if slot.expiry:
                slot.expiry.cancel()
            slot.active = slot.ready = slot.expiry = None

    server._clear_next_buffer = clear

    class NextHandler(original):
        _sc_next_buffer = True
        _preparing = False

        def _next_json(self, data, status=200):
            if self._preparing and status == 200 and isinstance(data, dict):
                self._candidate = data.get('url')
            return getattr(super(), send)(data, status)

        def _next_play(self, parsed):
            now = clock()
            use = _key(self.headers, parsed, 'X-SC-Next-Use')
            stage = _key(self.headers, parsed, 'X-SC-Next-Prepare')
            if use:
                with lock:
                    ready, slot.ready = slot.ready, None
                if (ready and ready.key == use and now - ready.created < MAX_AGE
                        and self.session_manager.get(ready.handle) is ready.session):
                    with lock:
                        slot.active = ready
                    note('Up Next reused a prepared episode')
                    return getattr(super(), send)({'url': ready.url}, 200)
                note('Up Next used normal resolution')
            if not stage or not preparing.acquire(blocking=False):
                return getattr(super(), play)(parsed)
            try:
                self._preparing, self._candidate = True, None
                result = getattr(super(), play)(parsed)
                self._preparing = False
                if self._candidate:
                    try:
                        self._prepare_episode(self._candidate, stage, now)
                    except Exception:
                        note('Up Next preload skipped; ordinary playback remains available')
                return result
            finally:
                self._preparing = False
                preparing.release()

        def _prepare_episode(self, url, key, start):
            dest = urlsplit(url)
            port = self.server.server_address[1]
            if (dest.scheme != 'http' or dest.hostname != '127.0.0.1' or dest.port != port
                    or not re.fullmatch(r'/stream/[\w.-]+', dest.path) or dest.query):
                return
            handle = dest.path.split('/')[-1]
            session = self.session_manager.get(handle)
            if session is None:
                return

            def allowed():
                return not slot.closed and clock() - start < 15 and healthy()

            if not allowed():
                return
            head, size, mime = _fetch(port, dest.path, 0, PREFIX - 1, _bounds, allowed)
            if not head.startswith(b'\x1a\x45\xdf\xa3') or size < PREFIX + TAIL or not allowed():
                return
            tail, total, _ = _fetch(port, dest.path, size - TAIL, size - 1, _bounds, allowed)
            if total != size or not allowed():
                return
            with lock:
                if slot.closed:
                    return
                if slot.expiry:
                    slot.expiry.cancel()
                slot.active = None
                slot.ready = SimpleNamespace(handle=handle, url=url, key=key, created=start,
                                             session=session, size=size, mime=mime, head=head, tail=tail)
                expiry = threading.Timer(MAX_AGE + 30, lambda: clear(expiry))
                expiry.daemon = True
                slot.expiry = expiry
                expiry.start()
            note('Up Next prepared the opening and index in memory')

        def _next_open(self, session, headers):
            opener = getattr(super(), upstream)
            with lock:
                cache = slot.active
                if cache and clock() - cache.created > MAX_AGE + 30:
                    slot.active = cache = None
            if (cache and cache.session is session and self.command == 'GET'
                    and urlsplit(self.path).path == '/stream/' + cache.handle):
                try:
                    result = _serve(cache, session, headers, opener, _bounds, note)
                    if result is not None:
                        return result
                except (ValueError, OSError, http.client.HTTPException):
                    pass
                # A nonmatching range uses the original path including failover.
            return opener(session, headers)

    setattr(NextHandler, play, NextHandler._next_play)
    setattr(NextHandler, send, NextHandler._next_json)
    setattr(NextHandler, upstream, NextHandler._next_open)
    server.RequestHandlerClass = NextHandler
