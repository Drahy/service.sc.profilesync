"""Synthetic Matroska blocks, paired H.264 fields and SC Helper responses."""

import io
import sys
from types import SimpleNamespace

import pytest

from integration import sc_server_failover as failover
from integration import sc_sony_playback as sony


def element(tag, value):
    return bytes.fromhex(tag) + (0x4000 + len(value)).to_bytes(2, 'big') + value


def ue(value):
    binary = format(value + 1, 'b')
    return '0' * (len(binary) - 1) + binary


def packet(raw):
    return len(raw).to_bytes(4, 'big') + raw


def field(frame, kind, bottom, *, idr=False, release=None, weights=False):
    bits = ue(0) + ue(kind) + ue(0) + format(frame % 512, '09b')
    bits += '1' + str(bottom) + (ue(24000) if idr else '') + '01000001'
    if release:
        is_b = kind == 6
        bits += '1' if is_b else ''
        bits += '01' + ue(0) + ue(5 if is_b else 3) + ue(0) + ue(0) + ue(3)
        bits += '0' if is_b else ''
        bits += ue(5) + ue(0)
        bits += (('1' + ue(38) + ue(6) + '0') if weights else '00') * (4 if is_b else 2)
        bits += '1' + ue(1) + ue(release[0]) + ue(1) + ue(release[1]) + ue(0)
    bits += '1' * (16 - len(bits) % 8)
    return packet((b'\x65' if idr else b'\x41') + int(bits, 2).to_bytes(len(bits) // 8, 'big'))


def sample(count=4, pair=(14, 13), weights=False, start=431, other=None, checksum=False):
    def block(track, content):
        return element('a3', bytes([128 + track, 0, 0, 0]) + content)

    track = element('83', b'\x01') + element('d7', b'\x02')
    track += element('86', b'V_MPEG4/ISO/AVC') + element('63a2', sony._CONFIG)
    header = element('1a45dfa3', b'')
    payload = element('1654ae6b', element('ae', track))
    blocks = element('bf', b'1234') if checksum else b''
    for i, t in enumerate([2] + [0] * (count - 1) + [5, 6]):
        packet_data = packet(sony._SPS) + packet(sony._PPS) if i == 0 else b''
        release = (2, 1) if t == 5 else pair if t == 6 else None
        frame = start + i + int(other == i)
        packet_data += field(frame, t, 0, idr=i == 0, release=release, weights=weights)
        packet_data += field(frame, t, 1)
        if i == count - 1:
            packet_data += packet(sony._WEIGHTED)
        blocks += block(1, b'audio untouched') + block(2, packet_data)
    return header + element('18538067', payload + element('1f43b675', blocks))


@pytest.mark.parametrize('count,weights,start', [(4, False, 431), (5, True, 200), (4, True, 510)])
def test_only_the_two_broken_field_releases_change(count, weights, start):
    raw = sample(count, weights=weights, start=start)
    pos, old, new = sony.correction(raw)
    assert raw[pos:pos + len(old)] == old
    fixed = raw[:pos] + new + raw[pos + len(old):]
    assert fixed == sample(count, (8, 7), weights, start)
    assert sony.correction(fixed) is None


@pytest.mark.parametrize('raw', [
    b'', b'not Matroska', sample(3), sample(6), sample(pair=(14, 11)),
    sample(other=3), sample(checksum=True), sample()[:-1],
    sample().replace(sony._CONFIG, bytes(len(sony._CONFIG))),
    sample().replace(sony._WEIGHTED, sony._PPS),
    sample().replace(b'V_MPEG4/ISO/AVC', b'V_MPEGH/ISO/HEV'),
    sample().replace(b'\x82\0\0\0', b'\x82\0\0\x02'),
    sample().replace(sony._SPS, bytes(len(sony._SPS))),
])
def test_unrecognized_or_incomplete_data_is_unchanged(raw):
    assert sony.correction(raw) is None


class Response(io.BytesIO):
    def __init__(self, data, start=0, stop=None):
        piece = data[start:stop]
        super().__init__(piece)
        self.headers = {'Content-Length': str(len(piece)),
                        'Content-Range': f'bytes {start}-{start + len(piece) - 1}/{len(data)}'}
        self.status = 206
        self.fp = object()

    def read(self, n=-1):
        # Split the upstream even inside a header or the corrected bytes.
        return super().read(min(n, 17) if n is not None and n >= 0 else -1)


@pytest.fixture
def serve(monkeypatch):
    entry = SimpleNamespace()

    class Handler:
        _sc_stream_registry = {'active': entry, 'previous': SimpleNamespace()}

        def _ouf(self, session, headers):
            return self.response

    server = SimpleNamespace(RequestHandlerClass=Handler)
    monkeypatch.setitem(sys.modules, 'server_failover', failover)
    monkeypatch.setattr(sony, '_current', lambda handle: handle == 'active')
    sony.install_sony_playback(server)
    wrapped = server.RequestHandlerClass
    sony.install_sony_playback(server)
    assert server.RequestHandlerClass is wrapped

    def request(response, path='/stream/active', method='GET'):
        handler = wrapped()
        handler.path, handler.command, handler.response = path, method, response
        return handler._ouf(None, {})

    return request


def test_repeated_and_partial_ranges_and_stop(serve):
    raw = sample() + b'more video'
    expected = sample(pair=(8, 7)) + b'more video'
    pos, old, _ = sony.correction(raw)
    response = Response(raw)
    with serve(response) as source:
        assert source.headers == response.headers and source.fp is response.fp
        assert source.read(0) == b'' and response.tell() == 0
        head = bytearray(pos + 1)
        assert source.readinto(head) == len(head)
        assert head + source.read(1) + source.read() == expected
    assert response.closed
    for start, stop in [(pos - 4, pos + 1), (pos, pos + 2), (pos + 1, None), (0, None)]:
        assert serve(Response(raw, start, stop)).read() == expected[start:stop]
    different = raw[:pos] + bytes(len(old)) + raw[pos + len(old):]
    assert serve(Response(different)).read() == different


def test_bypass_other_sources_and_ordinary_seeks(serve):
    raw = sample()
    response = Response(raw)
    assert serve(response, method='HEAD') is response
    for path in ('/webshare/active', '/stream/missing', '/stream/previous'):
        assert serve(response, path) is response
    response.headers['Content-Encoding'] = 'gzip'
    assert serve(response) is response
    later = Response(raw, 3)
    assert serve(later) is later
    assert serve(Response(b'unrelated data')).read() == b'unrelated data'
