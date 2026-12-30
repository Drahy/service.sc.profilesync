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


def field(frame, kind, bottom, *, idr=False, release=None, weights=False, paired=False, neutral=False):
    bits = ue(0) + ue(1 if neutral else kind) + ue(0) + format(frame % 512, '09b')
    bits += '1' + str(bottom) + (ue(24000) if idr else '') + format(65 + (bottom if paired else 0), '08b')
    if release and kind != 7:
        is_b = kind == 6
        bits += '1' if is_b else ''
        bits += ('1' + ue(1) + ue(1)) if neutral else '0'
        bits += '1' + ue(0) + ue(5 if is_b else 3) + ue(0) + ue(0) + ue(3)
        bits += '0' if is_b else ''
        bits += ue(5) + ue(0)
        for i in range(4 if is_b else 2):
            bits += '1' + ue(38) + ue(6) if weights else '0'
            bits += '1' + (ue(1) + ue(0)) * 2 if neutral and i < 2 else '0'
    if neutral:
        bits += '1' + ue(0)
    elif release:
        bits += '1' + ue(1) + ue(release[0]) + ue(1) + ue(release[1]) + ue(0)
    bits += '1' * (16 - len(bits) % 8)
    return packet((b'\x65' if idr else b'\x41') + int(bits, 2).to_bytes(len(bits) // 8, 'big'))


def sample(count=4, pair=(14, 13), weights=False, start=431, other=None, checksum=False,
           *, split=None, recovery=False, recovery_pair=(2, 1), between=b'', second_crc=False,
           paired=False, repeats=1, neutral=False):
    def block(track, content):
        return element('a3', bytes([128 + track, 0, 0, 0]) + content)

    track = element('83', b'\x01') + element('d7', b'\x02')
    track += element('86', b'V_MPEG4/ISO/AVC') + element('63a2', sony._CONFIG)
    header = element('1a45dfa3', b'')
    payload = element('1654ae6b', element('ae', track))
    blocks = element('bf', b'1234') if checksum else b''
    for i, t in enumerate([2] + [0] * (count - 1) + [5, 6] * repeats):
        if i == split:
            payload += element('1f43b675', blocks) + between
            blocks = (element('bf', b'1234') if second_crc else b'') + element('e7', b'\x00\xc8')
        packet_data = packet(sony._SPS) + packet(sony._PPS) if i == 0 else b''
        release = recovery_pair if t == 5 else pair if t == 6 else None
        frame = start + i + int(other == i)
        intra = recovery and i == count
        if intra:
            packet_data += packet(sony._SPS) + packet(sony._WEIGHTED) + packet(b'\x06sei')
        packet_data += field(frame, 7 if intra else t, 0, idr=i == 0, release=release,
                             weights=weights, paired=paired, neutral=neutral and t == 6 and i < count + 4)
        if intra:
            packet_data += packet(b'\x06sei')
        packet_data += field(frame, t, 1, paired=paired)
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


@pytest.mark.parametrize('split,recovery', [(5, True), (6, True), (None, True), (5, False)])
def test_consecutive_clusters_preserve_everything_except_the_verified_release(split, recovery):
    kwargs = dict(count=5, start=34, weights=True, split=split, recovery=recovery)
    raw = sample(**kwargs)
    pos, old, new = sony.correction(raw)
    assert old == raw[pos:pos + len(old)]
    fixed = raw[:pos] + new + raw[pos + len(old):]
    assert fixed == sample(pair=(8, 7), **kwargs)
    assert sony.correction(fixed) is None


def test_recovery_requires_matching_parameters_and_an_uninterrupted_opening():
    kwargs = dict(count=5, start=34, split=5, recovery=True)
    raw = sample(**kwargs)
    for candidate in (
        sample(**kwargs, recovery_pair=(4, 3)),
        sample(**kwargs, second_crc=True),
        sample(**kwargs, between=element('1654ae6b', b'')),
        sample(**kwargs, between=element('1f43b675', b'')),
        sample(**kwargs, other=5),
        raw.replace(packet(sony._SPS) + packet(sony._WEIGHTED),
                    packet(sony._SPS) + packet(sony._PPS)),
        raw.replace(packet(sony._SPS) + packet(sony._WEIGHTED),
                    packet(sony._SPS[:-1] + b'\x00') + packet(sony._WEIGHTED)),
        raw.replace(field(39, 5, 1), field(39, 7, 1)),
        raw[:-1],
    ):
        assert sony.correction(candidate) is None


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


@pytest.mark.parametrize('options', [{}, dict(count=5, split=5, recovery=True, start=34)])
def test_repeated_and_partial_ranges_and_stop(serve, options):
    raw = sample(**options) + b'more video'
    expected = sample(pair=(8, 7), **options) + b'more video'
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


def cluster_run(*recordings, padding=0, extra_lead=()):
    """Remux test pictures into separate clusters without a file-size shortcut."""
    def wide(tag, data):
        return bytes.fromhex(tag) + (0x10000000 + len(data)).to_bytes(4, 'big') + data

    def cluster(data):
        return wide('1f43b675', element('e7', b'\x00') + element('a3', data))

    out = []
    for recording in recordings:
        segment = next(x for x in sony._elements(recording, 0, len(recording)) if x[0] == 0x18538067)
        track, blocks = sony._elements(recording, *segment[1:])
        if not out:
            out.append(wide('1654ae6b', recording[track[1]:track[2]]))
        for kind, a, b in sony._elements(recording, *blocks[1:]):
            if kind == 0xa3 and recording[a] == 0x82:
                out.append(cluster(recording[a:b]))
                if recording[a + 4:b].startswith(sony._LEAD):
                    out.extend(cluster(b'\x81\x00\x00\x00' + b'A' * 8192) for _ in range(padding))
                    out.extend(cluster(b'\x82\x00\x00\x00' + content) for content in extra_lead)
    return element('1a45dfa3', b'') + wide('18538067', b''.join(out))


def non_reference(frame, second=None):
    def part(num, bottom):
        return field(num, 0, bottom).replace(b'\x41', b'\x01', 1)
    return part(frame, 0) + part(frame if second is None else second, 1)


@pytest.mark.parametrize('first,count', [(194, 5), (511, 4)])
def test_non_reference_fields_repeat_the_number_of_the_next_reference(serve, first, count):
    # A disposable pair before the regular lead-in, including a frame_num wrap.
    def remux(pair):
        return cluster_run(sample(count=count, pair=pair, start=first, weights=True),
                           extra_lead=[non_reference(first + 1)], padding=55)

    raw = remux((14, 13))
    fixed = remux((8, 7))
    pos, _, _ = sony.correction(raw)
    assert pos > 384 * 1024
    response = Response(raw)
    stream = serve(response)
    assert stream.read(80) == raw[:80]
    assert response.tell() < 1024
    assert stream.read(1024) + stream.read() == fixed[80:]
    assert serve(Response(raw, pos - 2, pos + 7)).read() == fixed[pos - 2:pos + 7]


def test_non_reference_pair_cannot_hide_a_jump_or_mixed_fields():
    for lead in (non_reference(196), non_reference(195, 196),
                 non_reference(195).replace(b'\x01', b'\x41', 1)):
        assert sony.correction(cluster_run(sample(start=194), extra_lead=[lead])) is None


def test_scan_restarts_only_at_another_verified_reset(serve):
    first = sample(other=2)
    valid = sample(pair=(8, 7))
    raw = cluster_run(first, sample(), valid, sample(count=5, recovery=True))
    fixed = cluster_run(first, valid, valid, sample(count=5, recovery=True, pair=(8, 7)))
    assert serve(Response(raw)).read() == fixed
    assert sony.correction(fixed) is None
    assert serve(Response(raw, 1)).read() == fixed[1:]


def test_consecutive_http_ranges_preserve_split_headers_and_fields(serve):
    raw = cluster_run(sample(start=194, count=5), extra_lead=[non_reference(195)])
    fixed = cluster_run(sample(start=194, count=5, pair=(8, 7)), extra_lead=[non_reference(195)])
    pos, _, _ = sony.correction(raw)
    cuts = [0, 3, 10, 63, 88, 113, 117, raw.index(sony._WEIGHTED) + 1, pos - 1, len(raw)]
    parts = [serve(Response(raw, a, b)).read() for a, b in zip(cuts, cuts[1:])]
    assert b''.join(parts) == fixed


def test_a_partial_first_encounter_never_applies_half_a_patch(serve):
    raw = sample()
    pos, _, _ = sony.correction(raw)
    first = serve(Response(raw, 0, pos + 1)).read()
    assert first + serve(Response(raw, pos + 1)).read() == raw


def test_incomplete_or_unrelated_ranges_cannot_supply_a_missing_prefix(serve):
    raw = sample()
    first = raw.index(sony._WEIGHTED) + 1
    assert serve(Response(raw, 0, first)).read() == raw[:first]
    skipped = Response(raw, first + 1)
    assert serve(skipped) is skipped
    changed = Response(raw + b'!', first)
    assert serve(changed) is changed


def test_a_fresh_stream_cannot_inherit_a_patch_after_a_header_change(serve):
    raw = sample()
    assert serve(Response(raw)).read() != raw
    other = raw.replace(sony._CONFIG, bytes(len(sony._CONFIG)))
    assert serve(Response(other)).read() == other


def test_skip_long_ordinary_runs_but_recheck_after_a_new_idr(serve):
    lead = sample(other=1)
    raw = cluster_run(lead, sample(count=4), padding=52)
    verified = cluster_run(lead, sample(count=4, pair=(8, 7)), padding=52)
    stream = serve(Response(raw))
    result = b''.join(iter(lambda: stream.read(4096), b''))
    assert result == verified


@pytest.mark.parametrize('count,first', [(2, 115), (3, 398), (4, 494), (5, 194)])
@pytest.mark.parametrize('weighted', [False, True])
def test_normalize_both_fields_and_preserve_every_other_byte(serve, count, first, weighted):
    opts = dict(count=count, paired=True, weights=weighted, repeats=3 if count < 4 else 1)
    raw = sample(start=first, **opts)
    expected = sample(start=0, neutral=count < 4, pair=(14, 13) if count < 4 else (8, 7), **opts)
    assert len(raw) == len(expected)
    stream = serve(Response(raw))
    assert b''.join(iter(lambda: stream.read(7), b'')) == expected
    # Starts and ends inside both the reset header and the rewritten B header.
    changes = [i for i, (a, b) in enumerate(zip(raw, expected)) if a != b]
    for i in (0, len(changes) // 2, -1):
        p = changes[i]
        assert serve(Response(raw, p, p + 1)).read() == expected[p:p + 1]
    assert serve(Response(raw, 8)).read() == expected[8:]
    assert serve(Response(expected)).read() == expected


def test_repeated_recovery_and_wrap_keep_the_offset_until_the_next_reset(serve):
    def series(first, second, corrected):
        def opening(n):
            return sample(start=n, paired=True, pair=(8, 7) if corrected else (14, 13))
        return cluster_run(opening(first), opening(second))

    raw = series(510, 207, False)
    fixed = series(0, 0, True)
    cut = raw.index(sony._WEIGHTED) + 1
    with serve(Response(raw)) as stream:
        assert stream.read(cut) == fixed[:cut]
    assert serve(Response(raw, 13, 30)).read() == fixed[13:30]
    assert serve(Response(raw, cut - 5)).read() == fixed[cut - 5:]
    # A full stream must prove the reset again, even at the same file size.
    wrong = raw.replace(sony._CONFIG, bytes(len(sony._CONFIG)))
    assert serve(Response(wrong)).read() == wrong


@pytest.mark.parametrize('count', [2, 3])
def test_short_opening_requires_two_complete_confirmed_releases(serve, count):
    opts = dict(count=count, paired=True)
    for raw in (sample(**opts), sample(**opts, repeats=2, other=count + 3),
                sample(**opts, repeats=2, pair=(14, 11)),
                sample(**opts, repeats=2)[:-1], sample(count=count, repeats=2)):
        assert serve(Response(raw)).read() == raw


def test_finite_first_request_does_not_start_a_partial_number_sequence(serve):
    raw = sample(paired=True, start=494, repeats=3)
    p, old, new = sony.correction(raw)
    expected = raw[:p] + new + raw[p + len(old):]
    cut = raw.index(field(501, 6, 1, paired=True)) + 6
    assert serve(Response(raw, 0, cut)).read() + serve(Response(raw, cut)).read() == expected


def test_field_pairs_after_splice_require_known_structure(serve):
    raw = sample(start=494, paired=True, repeats=3)
    first, old, new = sony.correction(raw)
    expected = sample(start=0, paired=True, repeats=3)
    expected = expected[:first] + new + expected[first + len(old):]
    assert serve(Response(raw)).read() == expected
    # An unexpected parameter set or malformed pair ends the run.
    pos = raw.index(field(500, 5, 1, paired=True))
    changed = raw[:pos] + field(503, 5, 1, paired=True) + raw[pos + len(field(500, 5, 1, paired=True)):]
    stop = changed.index(field(500, 5, 0, paired=True, release=(2, 1)))
    assert serve(Response(changed)).read() == expected[:stop] + changed[stop:]


def test_short_opening_can_span_clusters_and_closed_response(serve):
    raw = cluster_run(sample(count=2, paired=True, repeats=3, start=511, weights=True))
    expected = cluster_run(sample(count=2, paired=True, repeats=3, start=0, weights=True, neutral=True))
    cut = raw.index(field(517, 5, 1, paired=True)) + 6
    with serve(Response(raw)) as stream:
        assert stream.read(cut) == expected[:cut]
    assert serve(Response(raw, cut - 4)).read() == expected[cut - 4:]
