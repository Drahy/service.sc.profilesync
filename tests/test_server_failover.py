import io
import sys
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
    observed = SimpleNamespace(state=(True, 3, 0) if state is None else state, opened=[],
                               resolved=[], responses=[], messages=[], remembered=[], clock=clock,
                               alternate_rate=alternate_rate)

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
                if observed.alternate_rate is None:
                    return None
                if isinstance(observed.alternate_rate, Exception):
                    raise observed.alternate_rate
                if wrong_range:
                    start += 1
                response = Response(clock, start, end, observed.alternate_rate,
                                    b'0' * len(PAYLOAD) if wrong_bytes else PAYLOAD,
                                    on_read if stop_on_probe else None)
            else:
                response = Response(clock, start, end, 4096)
            observed.responses.append(response)
            return response

    install = SimpleNamespace(RequestHandlerClass=BaseHandler)
    failover.install_server_failover(install, lambda: 'fixture-token', observed.messages.append,
                                     lambda handle: observed.state, lambda: clock.t,
                                     lambda old, new: observed.remembered.append((old, new)))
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


@pytest.mark.parametrize('bad', ['wrong_bytes', 'wrong_range', 'stop_on_probe'])
def test_rejected_alternate_never_replaces_primary(bad):
    handler, manager, primary, _, entry, log, headers = setup(**{bad: True})
    for _ in range(2):
        response = handler._open_upstream_with_fallback(primary, headers)
        assert read_all(response) == PAYLOAD[START:END + 1]
        response.close()
    assert manager._sessions == {'primary': primary}
    assert entry.server == 'l01' and len(log.resolved) == 1
    assert len(log.messages) == (0 if bad == 'stop_on_probe' else 1)
    assert all(r.io.closed for r in log.responses)


def test_start_of_file_checks_sustained_buffering_earlier_without_skipping_bytes():
    handler, _, primary, _, _, log, _ = setup()
    with handler._open_upstream_with_fallback(primary, {'Range': f'bytes=0-{END}'}) as response:
        prefix = b''.join(response.read(4096) for _ in range(3))
        assert not log.resolved
        prefix += response.read(4096)
        assert len(log.resolved) == 1 and 4 <= log.clock.t < 5
        assert prefix + read_all(response) == PAYLOAD[:END + 1]


@pytest.mark.parametrize('failure', [20_000, None, TimeoutError('fixture-token')])
def test_transient_failure_can_recover_at_the_current_byte_after_fresh_stalls(failure):
    handler, manager, primary, secondary, entry, log, headers = setup(alternate_rate=failure)
    with handler._open_upstream_with_fallback(primary, headers) as response:
        prefix = b''.join(response.read(CHUNK) for _ in range(5))
        assert len(log.resolved) == 1 and manager._sessions == {'primary': primary}
        assert not log.remembered and '20s' in log.messages[0]
        log.alternate_rate = 4_000_000
        # A late response must not consume the cooldown while probing.
        prefix += b''.join(response.read(CHUNK) for _ in range(11))
        assert len(log.resolved) == 1
        prefix += response.read(CHUNK)
        assert len(log.resolved) == 2 and entry.server == 'b01'
        assert prefix + read_all(response) == PAYLOAD[START:END + 1]
    with handler._open_upstream_with_fallback(secondary, headers) as reopened:
        assert read_all(reopened) == PAYLOAD[START:END + 1]
    assert len(log.resolved) == 2 and manager._sessions == {'primary': secondary}
    assert all(r.io.closed for r in log.responses)
    assert 'fixture-token' not in ''.join(log.messages)


@pytest.mark.parametrize('state', [None, (False, 3, 80)])
def test_cooldown_does_not_schedule_a_probe_during_pause_seek_or_healthy_playback(state):
    handler, manager, primary, _, _, log, headers = setup(alternate_rate=20_000)
    with handler._open_upstream_with_fallback(primary, headers) as response:
        for _ in range(5):
            response.read(CHUNK)
        log.state = state
        log.alternate_rate = 4_000_000
        read_all(response)
    assert len(log.resolved) == 1 and manager._sessions == {'primary': primary}


def test_overlapping_ranges_share_delays_and_stop_after_two_retries():
    handler, manager, primary, _, _, log, headers = setup(alternate_rate=20_000)
    with handler._open_upstream_with_fallback(primary, headers) as first:
        with handler._open_upstream_with_fallback(primary, headers) as second:
            for _ in range(4):
                second.read(CHUNK)
            for _ in range(3):
                first.read(CHUNK)
            assert len(log.resolved) == 1
            for _ in range(11):
                second.read(CHUNK)
            assert len(log.resolved) == 1
            second.read(CHUNK)
            assert len(log.resolved) == 2 and '60s' in log.messages[-1]
            for _ in range(31):
                first.read(CHUNK)
            assert len(log.resolved) == 2
            first.read(CHUNK)
            assert len(log.resolved) == 3
            read_all(first)
            read_all(second)
    assert len(log.resolved) == 3 and manager._sessions == {'primary': primary}
    assert all(r.io.closed for r in log.responses) and not log.remembered


def test_busy_wake_lock_does_not_disable_future_probes_or_block_the_reader():
    handler, _, primary, _, entry, log, headers = setup()
    with handler._open_upstream_with_fallback(primary, headers) as response:
        with entry.lock:
            prefix = b''.join(response.read(CHUNK) for _ in range(5))
        assert not log.resolved
        assert prefix + read_all(response) == PAYLOAD[START:END + 1]
    assert len(log.resolved) == 1


def test_pausing_or_seeking_clears_buffering_samples():
    handler, manager, primary, _, _, log, headers = setup()
    response = handler._open_upstream_with_fallback(primary, headers)
    for _ in range(4):
        assert response.read(CHUNK)
    log.state = None
    assert response.read(CHUNK)
    log.state = True, 3, 0
    for _ in range(2):
        assert response.read(CHUNK)
    assert not log.resolved and manager._sessions == {'primary': primary}
    log.state = False, 3, 80
    assert response.read(CHUNK)
    response.close()


def test_two_brief_stalls_fifteen_seconds_apart_trigger_one_probe():
    handler, _, primary, _, _, log, headers = setup(state=(True, 3, None))
    with handler._open_upstream_with_fallback(primary, headers) as response:
        for _ in range(3):
            response.read(CHUNK)
        log.state = False, 3, 30
        for _ in range(7):
            response.read(CHUNK)
        assert not log.resolved
        log.state = True, 3, None
        response.read(CHUNK)
        assert len(log.resolved) == 1


@pytest.mark.parametrize(('duration', 'fill', 'expected'), [
    (3, 3, True), (3, 80, False), (3, None, False), (400, 0, False),
])
def test_low_cache_requires_sustained_inadequate_throughput(duration, fill, expected):
    handler, _, primary, _, _, log, headers = setup(state=(False, duration, fill))
    with handler._open_upstream_with_fallback(primary, headers) as response:
        for _ in range(4):
            response.read(CHUNK)
        assert not log.resolved
        response.read(CHUNK)
        assert bool(log.resolved) is expected


@pytest.mark.parametrize('outcome', ['stable', 'paused', 'stalled', 'low', 'expired', 'replaced'])
def test_only_confirmed_recovery_is_remembered(outcome):
    handler, manager, primary, _, _, log, headers = setup(server_choice='b01')
    with handler._open_upstream_with_fallback(primary, headers) as response:
        for _ in range(5):
            response.read(CHUNK)
        assert len(log.resolved) == 1 and not log.remembered
        response.read(failover.PROBE_BYTES)
        log.state = False, 3, 60
        log.clock.t += 2
        response.read(CHUNK)
        assert not log.remembered
        if outcome == 'replaced':
            manager._sessions['primary'] = primary
        log.state = {'paused': None, 'stalled': (True, 3, 50),
                     'low': (False, 3, 3)}.get(outcome, log.state)
        log.clock.t += 50 if outcome == 'expired' else 6
        response.read(CHUNK)
        log.clock.t += 6
        response.read(CHUNK)
        assert log.remembered == ([('b01', 'l01')] if outcome == 'stable' else [])


def test_newer_selection_and_speed_test_timestamp_are_preserved(monkeypatch):
    key = 'stream.adv.speedtest.best_server'
    settings = {key: 'custom', 'stream.adv.speedtest.last': '123'}
    addon = SimpleNamespace(getSetting=settings.get, setSetting=settings.__setitem__)
    monkeypatch.setitem(sys.modules, 'xbmcaddon', SimpleNamespace(Addon=lambda name: addon))
    assert not failover.remember_server('l01', 'b01')
    assert settings[key] == 'custom'
    settings[key] = 'l01'
    assert failover.remember_server('l01', 'b01')
    assert settings == {key: 'b01', 'stream.adv.speedtest.last': '123'}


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
