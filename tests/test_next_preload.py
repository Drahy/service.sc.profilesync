"""Prove the preload is optional, scoped to one transition and byte preserving."""

import io
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from integration import sc_next_buffer as buf
from integration import sc_next_queue as queue
from integration import sc_server_failover as failover
from integration import sc_wake_streams as wake

MEDIA = b'\x1a\x45\xdf\xa3' + bytes(range(251)) * 12000
ROUTE = '/Play/55/4/2'
STREAM = dict(provider='kraska', sid=7, size=len(MEDIA), filename='test.mkv', url='/ws2/sample/7')
KEY = queue._key(ROUTE, STREAM, {}, 'profile')
ARGS = 'ident=verified&token=token-one&server=b01'


@pytest.mark.parametrize('position,duration,offset,eligible', [
    (1090, 1300, 1120, True), (1121, 1300, 1120, False),
    (1080, 1300, 1120, False), (130, 150, None, True),
    (130, 150, 500, True), (0, 0, 0, False)])
def test_only_prepare_close_to_credits_or_end(position, duration, offset, eligible):
    assert queue._due(position, duration, offset) == eligible


def test_key_requires_the_same_route_file_account_and_preferences():
    assert KEY and queue._key(ROUTE, dict(STREAM, url='/ws2/new-ticket/7'), {}, 'profile') == KEY
    for changes in (dict(sid=8), dict(size=1), dict(filename='other'), dict(provider='webshare')):
        assert queue._key(ROUTE, dict(STREAM, **changes), {}, 'profile') != KEY
    assert queue._key('/Play/55/4/3', STREAM, {}, 'profile') != KEY
    assert queue._key(ROUTE, STREAM, {'hevc': 1}, 'profile') != KEY
    assert queue._key(ROUTE, STREAM, {}, 'other') != KEY
    assert not queue._key('/Play/55', STREAM, {}, 'profile')
    assert not queue.use_key({'url': ROUTE}, STREAM)


def test_one_attempt_per_active_episode(monkeypatch):
    launched = []
    player = SimpleNamespace(_active_playback_context='current', current_time=99, total_time=140)
    player._next_plan = ('current', ROUTE, 121)
    monkeypatch.setattr(queue, '_allowed', lambda *_: False)
    queue.tick(player)
    assert player._next_plan
    monkeypatch.setattr(queue, '_allowed', lambda *_: True)
    monkeypatch.setattr(queue.threading, 'Thread', lambda **kw: SimpleNamespace(start=lambda: launched.append(kw['args'])))
    queue.tick(player)
    queue.tick(player)
    player._next_plan = ('old', ROUTE, 121)
    queue.tick(player)
    assert launched == [(player, 'current', ROUTE)]


class Response(io.BytesIO):
    def __init__(self, data, start, end, partial):
        super().__init__(data[start:end + 1])
        self.status = 206 if partial else 200
        self.headers = {'Content-Length': str(end - start + 1)}
        if partial:
            self.headers['Content-Range'] = f'bytes {start}-{end}/{len(data)}'
        self.fp = object()


def origin(data, headers):
    span = headers.get('Range', '')
    a, b = span[6:].split('-') if span else ('0', '')
    return Response(data, int(a), int(b or len(data) - 1), bool(span))


def test_verified_overlap_and_every_byte_at_read_boundaries():
    cache = SimpleNamespace(size=len(MEDIA), head=MEDIA[:buf.PREFIX], tail=MEDIA[-buf.TAIL:], mime=None)
    def open_range(_, headers):
        return origin(MEDIA, headers)
    for start, stop, requested in [(0, len(MEDIA), False), (0, len(MEDIA), True),
                                   (37, len(MEDIA), True), (0, 4096, True),
                                   (len(MEDIA) - 19113, len(MEDIA) - 50, True)]:
        headers = {'Range': f'bytes={start}-{stop-1}'} if requested else {}
        with buf._serve(cache, None, headers, open_range, failover._bounds, lambda _: None) as response:
            assert failover._bounds(response) == (start, stop-1, len(MEDIA))
            assert response.read(0) == b''
            first = bytearray(min(341, stop - start))
            assert response.readinto(first) == len(first)
            rest = b''.join(iter(lambda: response.read(32771), b''))
            assert first + rest == MEDIA[start:stop]
    for span in ('bytes=0-4,9-20', 'bytes=100000-2400000', 'bytes=2500000-', 'bytes=-512'):
        assert buf._serve(cache, None, {'Range': span}, open_range, failover._bounds, print) is None


@pytest.mark.parametrize('bad', ['ignore', 'size', 'overlap'])
def test_invalid_continuation_is_closed_instead_of_spliced(bad):
    cache = SimpleNamespace(size=len(MEDIA), head=MEDIA[:buf.PREFIX], tail=MEDIA[-buf.TAIL:], mime=None)
    data = MEDIA + b'!' if bad == 'size' else b'!' * len(MEDIA) if bad == 'overlap' else MEDIA
    response = origin(data, {} if bad == 'ignore' else {'Range': f'bytes={buf.PREFIX-buf.OVERLAP}-'})
    assert buf._serve(cache, None, {}, lambda *_: response, failover._bounds, print) is None
    assert response.closed


@pytest.fixture
def proxy(monkeypatch):
    monkeypatch.setitem(sys.modules, 'server_failover', failover)
    obs = SimpleNamespace(requests=[], sessions={}, log=[], t=0, allowed=True)

    class Handler(BaseHTTPRequestHandler):
        session_manager = obs.sessions

        def log_message(self, *_):
            pass

        def _hp(self, parsed):
            handle = 'item%d' % len(obs.sessions)
            obs.sessions[handle] = SimpleNamespace()
            self._sj({'url': 'http://127.0.0.1:%s/stream/%s' % (self.server.server_port, handle)})

        def _sj(self, data, status=200):
            self.send_response(status)
            self.end_headers()
            self.wfile.write(data['url'].encode())

        def _ouf(self, session, headers):
            obs.requests.append(headers.get('Range'))
            return origin(MEDIA, headers)

        def _hs(self, parsed):
            session = obs.sessions[parsed.path.rsplit('/', 1)[1]]
            with self._ouf(session, dict(self.headers)) as response:
                self.send_response(response.status)
                for k, v in response.headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(response.read())

        def do_GET(self):
            parsed = urlsplit(self.path)
            return self._hp(parsed) if parsed.path == '/play' else self._hs(parsed)

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        wake.install_wake_streams(server, lambda: None)
        buf.install_next_buffer(server, obs.log.append, lambda: obs.allowed, lambda: obs.t)
        failover.install_server_failover(server, lambda: None, obs.log.append, lambda _: None)
        worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01})
        worker.start()

        def request(path, headers):
            con = buf.http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=4)
            try:
                con.request('GET', path, headers=headers)
                with con.getresponse() as r:
                    assert r.status in (200, 206)
                    return r.read()
            finally:
                con.close()

        obs.request = request
        obs.clear = server._clear_next_buffer
        obs.resolve = lambda how, key=KEY, args=ARGS: urlsplit(request('/play?' + args, {
            'X-SC-Next-' + how: key}).decode()).path
        try:
            yield obs
        finally:
            server._clear_next_buffer()
            server.shutdown()
            worker.join(1)


def test_end_to_end_preload_does_not_repeat_resolution(proxy):
    path = proxy.resolve('Prepare')
    assert proxy.requests == [
        f'bytes=0-{buf.PREFIX-1}', f'bytes={len(MEDIA)-buf.TAIL}-{len(MEDIA)-1}']
    assert proxy.resolve('Use') == path
    assert proxy.request(path, {}) == MEDIA
    assert proxy.request(path, {'Range': f'bytes={len(MEDIA)-4096}-'}) == MEDIA[-4096:]
    assert len(proxy.requests) == 3 and proxy.requests[-1] == f'bytes={buf.PREFIX-buf.OVERLAP}-'
    assert proxy.resolve('Use') != path
    assert not any('token-one' in line or KEY in line for line in proxy.log)


@pytest.mark.parametrize('case', ['expired', 'account', 'server', 'different', 'stopped', 'busy', 'manual'])
def test_miss_preserves_normal_playback(proxy, case):
    proxy.allowed = case != 'busy'
    path = proxy.resolve('Prepare')
    if case == 'expired':
        proxy.t += 120
    if case == 'stopped':
        proxy.sessions['item0'] = None
    if case == 'busy':
        assert not proxy.requests
    args = ARGS.replace('token-one', 'other') if case == 'account' else ARGS
    if case == 'server':
        args = ARGS.replace('b01', 'l01')
    fresh = proxy.resolve('Manual' if case == 'manual' else 'Use',
                          'a' * 64 if case == 'different' else KEY, args)
    assert fresh != path
    assert proxy.request(fresh, {}) == MEDIA
    assert proxy.requests[-1] is None


@pytest.mark.parametrize('abort', [None, 'cancel', 'account', 'manual', 'no_candidate', 'health'])
def test_prepare_uses_account_and_file_without_publishing_a_player_session(monkeypatch, abort):
    context = 'previous'
    window = {'sc.helper.port': '43210', 'SC.next_buffer.port': '43210',
              'SC.play_item': context, 'SC.helper.proxy_session': 'current'}
    player = SimpleNamespace(win=SimpleNamespace(getProperty=lambda k: window.get(k, '')))
    catalog = []
    calls = []
    prefs = {'hevc': 0}
    settings = {'system.auth_token': 'user', 'stream.adv.speedtest.best_server': 'b01'}
    kr = SimpleNamespace(get_token=lambda: 'current-account')

    def fake(name, **attrs):
        monkeypatch.setitem(sys.modules, name, SimpleNamespace(**attrs))

    for name in ('resources', 'resources.lib', 'resources.lib.api', 'resources.lib.gui'):
        fake(name)
    fake('xbmc', getCondVisibility=lambda _: True)
    fake('resources.lib.api.kraska', getKraInstance=lambda: kr)
    fake('resources.lib.api.sc', Sc=SimpleNamespace(parental_control_is_active=lambda: False))
    fake('resources.lib.kodiutils', get_setting=settings.get,
         get_setting_as_bool=lambda _: abort != 'manual')
    fake('resources.lib.gui.item', SCPlayItem=SimpleNamespace(
        preview_stream=lambda streams, data: streams[0] if data['id'] == '55' else None))

    def request(path, query, account):
        catalog.append((path, query))
        if path == ROUTE:
            if abort == 'cancel':
                window['SC.play_item'] = 'another'
            if abort == 'account':
                settings['system.auth_token'] = 'new'
            return {'info': {'id': '55'}, 'strms': [] if abort == 'no_candidate' else [STREAM]}
        return {'version': 1, 'v1': 'fixture'}

    class Client:
        def __init__(self, host, port, timeout):
            assert host == '127.0.0.1' and port == 43210 and timeout <= 8

        def request(self, method, path, headers):
            calls.append(headers['X-SC-Next-Prepare'])

        def getresponse(self):
            return io.BytesIO(b'{}')

        def close(self):
            pass

    monkeypatch.setattr(queue, '_prefs', lambda: prefs)
    monkeypatch.setattr(queue, '_catalog', request)
    monkeypatch.setattr(queue.http.client, 'HTTPConnection', Client)
    monkeypatch.setattr(queue, '_allowed', lambda p, x: x == window['SC.play_item'] and abort != 'health')
    queue._worker(player, context, ROUTE)
    args = dict(url=ROUTE, sc_next_resume='1', sc_next_token='1' * 32)
    if abort:
        assert not calls
    else:
        assert calls == [queue.use_key(args, STREAM)]
        assert catalog == [(ROUTE, None), (STREAM['url'], prefs)]
    assert window['SC.helper.proxy_session'] == 'current'
    assert window['SC.play_item'] == ('another' if abort == 'cancel' else 'previous')
    assert not queue._lock.locked()


def test_explicit_cancellation_releases_the_next_slot(proxy):
    path = proxy.resolve('Prepare')
    proxy.clear()
    assert proxy.resolve('Use') != path
