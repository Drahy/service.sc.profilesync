import io
import threading
from types import SimpleNamespace

import pytest

from integration import sc_server_failover as failover


PAYLOAD = b''.join(i.to_bytes(4, 'big') for i in range(300_000))
START = 20_000
END = len(PAYLOAD) - 5
CHUNK = 8192


class Response:
    def __init__(self, clock, start, end, rate, payload=PAYLOAD, on_read=None, encoding='identity'):
        self.headers = {'Content-Range': f'bytes {start}-{end}/{len(payload)}',
                        'Content-Length': str(end - start + 1), 'Content-Encoding': encoding}
        self.io = io.BytesIO(payload[start:end + 1])
        self.clock, self.rate, self.on_read = clock, rate, on_read
        self.fp = object()

    def getcode(self):
        return 206

    def read(self, size=-1):
        data = self.io.read(size)
        self.clock.t += len(data) / self.rate
        if self.on_read:
            self.on_read()
        return data

    def close(self):
        self.io.close()


def setup(*, state=None, alternate_rate=4_000_000, wrong_bytes=False, wrong_range=False,
          stop_on_probe=False, server_choice='l01'):
    clock = SimpleNamespace(t=0)
    manager = SimpleNamespace(_sessions={}, _lock=threading.Lock())
    manager.get = manager._sessions.get
    primary = SimpleNamespace(session_id='primary')
    secondary = SimpleNamespace(session_id='alternate')
    manager._sessions['primary'] = primary
    entry = SimpleNamespace(server=server_choice, ident='fixture-item', lock=threading.Lock())
    observed = SimpleNamespace(state=(True, 3) if state is None else state, opened=[],
                               resolved=[], responses=[], messages=[])

    class BaseHandler:
        path, command = '/stream/primary', 'GET'
        session_manager = manager
        server = SimpleNamespace(server_address=('127.0.0.1', 12345))
        _sc_stream_registry = {'primary': entry}

        def _resolve_again(self, original, token, server):
            observed.resolved.append((original.ident, token, server))
            manager._sessions['alternate'] = secondary
            return {'url': 'http://127.0.0.1:12345/stream/alternate'}

        def _open_upstream_with_fallback(self, session, headers):
            observed.opened.append((session, dict(headers)))
            start, end = map(int, headers['Range'][6:].split('-'))
            on_read = lambda: setattr(self, '_sc_cancelled', True)
            if session is secondary:
                if wrong_range:
                    start += 1
                response = Response(clock, start, end, alternate_rate,
                                    b'0' * len(PAYLOAD) if wrong_bytes else PAYLOAD,
                                    on_read if stop_on_probe else None)
            else:
                response = Response(clock, start, end, 4096)
            observed.responses.append(response)
            return response

    install = SimpleNamespace(RequestHandlerClass=BaseHandler)
    failover.install_server_failover(install, lambda: 'fixture-token', observed.messages.append,
                                     lambda handle: observed.state, lambda: clock.t)
    observed.messages.clear()
    handler = install.RequestHandlerClass()
    headers = {'Range': f'bytes={START}-{END}'}
    return handler, manager, primary, secondary, entry, observed, headers


def read_all(response):
    return b''.join(iter(lambda: response.read(CHUNK), b''))


def test_sustained_buffering_switches_exact_bytes_and_preserves_handle():
    handler, manager, primary, secondary, entry, log, headers = setup()
    response = handler._open_upstream_with_fallback(primary, headers)
    initial_headers = response.headers
    initial_socket = response.fp
    assert read_all(response) == PAYLOAD[START:END + 1]
    assert response.headers is initial_headers and response.fp is not initial_socket
    assert log.responses[0].io.closed
    response.close()
    assert log.responses[1].io.closed
    assert log.resolved == [('fixture-item', 'fixture-token', 'b01')]
    assert manager._sessions == {'primary': secondary}
    assert secondary.session_id == 'primary' and entry.server == 'b01'
    requested = log.opened[1][1]['Range']
    resume = int(requested.split('=')[1].split('-')[0])
    assert resume > START and log.opened[1][0] is secondary
    assert log.opened[1][1]['Accept-Encoding'] == 'identity'
    assert len(log.messages) == 1 and 'fixture-token' not in log.messages[0]


def test_readinto_and_context_manager_follow_the_live_upstream():
    handler, _, primary, _, _, log, headers = setup()
    buf = bytearray(CHUNK)
    with handler._open_upstream_with_fallback(primary, headers) as response:
        body = b''.join(bytes(buf[:length]) for length in iter(lambda: response.readinto(buf), 0))
    assert body == PAYLOAD[START:END + 1] and len(log.resolved) == 1
    assert all(r.io.closed for r in log.responses)


@pytest.mark.parametrize('bad', ['wrong_bytes', 'wrong_range', 'slow', 'stop'])
def test_rejected_alternate_never_replaces_primary(bad):
    options = {'slow': {'alternate_rate': 20_000}, 'stop': {'stop_on_probe': True}}
    handler, manager, primary, _, entry, log, headers = setup(**options.get(bad, {bad: True}))
    for _ in range(2):
        response = handler._open_upstream_with_fallback(primary, headers)
        assert read_all(response) == PAYLOAD[START:END + 1]
        response.close()
    assert manager._sessions == {'primary': primary}
    assert entry.server == 'l01' and len(log.resolved) == 1 and not log.messages
    assert all(r.io.closed for r in log.responses)


def test_pausing_or_seeking_clears_buffering_samples():
    handler, manager, primary, _, _, log, headers = setup()
    response = handler._open_upstream_with_fallback(primary, headers)
    for _ in range(6):
        assert response.read(CHUNK)
    log.state = None
    assert response.read(CHUNK)
    log.state = True, 3
    for _ in range(4):
        assert response.read(CHUNK)
    assert not log.resolved and manager._sessions == {'primary': primary}
    log.state = False, 3
    assert response.read(CHUNK)
    response.close()


@pytest.mark.parametrize(('command', 'path', 'server'), [
    ('HEAD', '/stream/primary', 'l01'), ('GET', '/webshare/primary', 'l01'),
    ('GET', '/stream/unknown', 'l01'), ('GET', '/stream/primary', None),
])
def test_only_registered_kra_get_responses_are_wrapped(command, path, server):
    handler, _, primary, _, _, log, headers = setup(server_choice=server)
    handler.path, handler.command = path, command
    response = handler._open_upstream_with_fallback(primary, headers)
    assert isinstance(response, Response)
    assert read_all(response) == PAYLOAD[START:END + 1] and not log.resolved
    response.close()
