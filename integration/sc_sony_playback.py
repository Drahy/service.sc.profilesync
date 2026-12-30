"""Repair a broken PAFF H.264 splice before Kodi feeds the Sony decoder."""

import io
import json
from urllib.parse import urlsplit


# This encoder switches PPS after a short re-encoded lead-in. Only these
# parameter sets have been verified: two fields, 9-bit frame_num, 8-bit POC,
# four reference frames, two active entries per list and explicit B weights.
_SPS = bytes.fromhex('67640028ac34a501e0111f780a10101014000003000400000300ca50')
_PPS = bytes.fromhex('68ea475250')
_WEIGHTED = bytes.fromhex('68ea575250')
_CONFIG = bytes.fromhex('01640028ffe1001c') + _SPS + b'\x01\x00\x05' + _PPS
_LIMIT = 384 * 1024


def _check(condition):
    if not condition:
        raise ValueError('unsupported stream')


def _vint(data, pos, identifier=False):
    width = 9 - data[pos].bit_length()
    end = pos + width
    _check(width <= (4 if identifier else 8) and end <= len(data))
    value = int.from_bytes(data[pos:end], 'big')
    return (value if identifier else value ^ (1 << (7 * width))), end


def _elements(data, pos, end):
    while pos < min(end, len(data)):
        tag, size_at = _vint(data, pos, True)
        size, start = _vint(data, size_at)
        pos = start + size
        # Never invalidate a Matroska checksum or parse across a parent.
        _check(tag != 0xbf and pos <= end)
        yield tag, start, pos


def _video_blocks(data):
    """Yield only complete, unlaced SimpleBlocks from the first AVC track."""
    _check(data.startswith(b'\x1aE\xdf\xa3'))
    segment = next(x for x in _elements(data, 0, 1 << 60) if x[0] == 0x18538067)
    track = None
    clusters = 0
    for tag, start, end in _elements(data, *segment[1:]):
        if clusters and tag != 0x1f43b675:
            return  # Do not cross intervening metadata or a new track definition.
        if tag == 0x1654ae6b:  # Tracks
            for kind, a, b in _elements(data, start, end):
                if kind != 0xae:
                    continue
                fields = {k: data[i:j] for k, i, j in _elements(data, a, b)
                          if k in (0x83, 0xd7, 0x86, 0x63a2, 0x6d80)}
                if fields.get(0x83) == b'\x01':
                    _check(track is None and 0x6d80 not in fields
                           and fields.get(0x86) == b'V_MPEG4/ISO/AVC'
                           and fields.get(0x63a2) == _CONFIG)
                    _check(0 < len(fields[0xd7]) <= 8)
                    track = int.from_bytes(fields[0xd7], 'big')
        if tag != 0x1f43b675:  # Cluster
            continue
        _check(track)
        clusters += 1
        for kind, a, b in _elements(data, start, end):
            _check(kind != 0xa0)  # BlockGroup may carry a codec state change.
            if kind != 0xa3:
                continue
            number, header = _vint(data, a)
            if number == track:
                _check(header + 3 < b <= len(data) and not data[header + 2] & 6)
                yield header + 3, b
        # A muxer can put the recovery picture at the start of the next cluster.
        if clusters == 2:
            return


def _units(data, start, end):
    units = []
    while start < end:
        size = int.from_bytes(data[start:start + 4], 'big')
        start += 4
        _check(0 < size <= end - start and len(units) < 12)
        units.append((data[start] & 31, start, start + size))
        start += size
    return units


class _Bits:
    """Bounded slice header reader for the parameter sets above."""

    def __init__(self, data, start, end):
        self.raw = data[start:min(end, start + 64)]
        self.bits = ''.join(format(b, '08b') for b in self.raw)
        self.pos = 0

    def take(self, width=1):
        a = self.pos
        self.pos += width
        _check(self.pos <= len(self.bits))
        return int(self.bits[a:self.pos], 2)

    def ue(self):
        zeros = self.bits.index('1', self.pos) - self.pos
        _check(zeros <= 16)
        self.pos += zeros
        return self.take(zeros + 1) - 1

    def _weighted_lists(self, is_b):
        if is_b:
            self.take()  # direct_spatial_mv_pred_flag
        _check(not self.take())  # default number of active references
        # Exactly two short-term list modifications on L0, none on L1.
        _check(self.take() and self.ue() == 0 and self.ue() == (5 if is_b else 3)
               and self.ue() == 0 and self.ue() == 0 and self.ue() == 3)
        if is_b:
            _check(not self.take())
        _check(self.ue() <= 7 and self.ue() <= 7)
        for _ref in range(4 if is_b else 2):
            for count in (2, 4):  # luma, chroma (signed values have the same code lengths)
                if self.take():
                    for _ in range(count):
                        self.ue()

    def marking(self, slice_type):
        # An intra-coded top field (all-I slice type 7) has no prediction lists.
        if slice_type != 7:
            self._weighted_lists(slice_type == 6)
        _check(self.take() and self.ue() == 1)
        offset = self.pos
        first = self.ue()
        _check(self.ue() == 1)
        second = self.ue()
        _check(self.ue() == 0 and b'\x00\x00\x03' not in self.raw[:(self.pos + 7) // 8])
        return offset, (first, second)


def _find(data):
    """Match the entire splice, not an arbitrary sequence inside compressed data."""
    weighted = None
    first = None
    for index, (start, end) in enumerate(_video_blocks(data)):
        units = _units(data, start, end)
        kinds = [t for t, _, _ in units if t != 6]  # allow SEI
        recovery = index == weighted and kinds == [7, 8, 1, 1]
        if not index or recovery:
            _check(kinds == ([7, 8, 1, 1] if recovery else [7, 8, 5, 1]))
            _check(units[0][0] == 7 and units[1][0] == 8)
            _check(data[units[0][1]:units[0][2]] == _SPS)
            _check(data[units[1][1]:units[1][2]] == (_WEIGHTED if recovery else _PPS))
        elif weighted:
            _check(kinds == [1, 1])
        else:
            _check(index <= 4 and kinds in ([1, 1], [1, 1, 8]))
        expected = 2 if not index else 0
        if weighted:
            expected = 5 if index == weighted else 6
        fields = [(a, b) for kind, a, b in units if kind in (1, 5)]
        for bottom, (a, b) in enumerate(fields):
            bits = _Bits(data, a, b)
            _check(bits.take(8) == (0x65 if not index and not bottom else 0x41))
            _check(bits.ue() == 0)
            typ = bits.ue()
            _check(bits.ue() == 0)
            frame = bits.take(9)
            _check(bits.take(2) == 2 + bottom)
            if first is None:
                first = frame
                _check(bits.ue() == 24000)
            _check(frame == (first + index) % 512)
            bits.take(8)  # pic_order_cnt_lsb
            _check(typ == (7 if recovery and not bottom else expected))
            if weighted and not bottom:
                offset, pair = bits.marking(typ)
                if typ in (5, 7):
                    _check(pair == (2, 1))
                else:
                    _check(pair == (14, 13))
                    target = a, offset
        if weighted and index == weighted + 1:
            return _correction(data, *target)
        if kinds[-1] == 8:
            _check(index in (3, 4) and units[-1][0] == 8
                   and data[units[-1][1]:units[-1][2]] == _WEIGHTED)
            weighted = index + 1


def _correction(data, start, bit):
    # MMCO 1 names both fields of frame N-7, before the opening IDR.
    # Retire the obsolete N-4 pair instead. Codes 14/13 -> 8/7 have identical
    # Exp-Golomb widths. Leave the intervening MMCO and all slice data intact.
    pos, shift = divmod(bit, 8)
    pos += start
    width = (shift + 17 + 7) // 8
    old = bytes(data[pos:pos + width])
    # The unsigned code for x ends in the binary representation of x + 1.
    mask = ((15 ^ 9) << 10 | (14 ^ 8)) << (width * 8 - shift - 17)
    new = (int.from_bytes(old, 'big') ^ mask).to_bytes(width, 'big')
    adjacent = data[pos - 2:pos] + new + data[pos + width:pos + width + 2]
    _check(all(b'\x00\x00' + bytes([i]) not in adjacent for i in range(4)))
    return pos, old, new


def correction(data):
    try:
        return _find(data)
    except (ValueError, KeyError, IndexError, StopIteration):
        return None


def _current(handle):
    import xbmcgui

    try:
        session = xbmcgui.Window(10000).getProperty('SC.helper.proxy_session')
        return json.loads(session).get('session_id') == handle
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return False


class _StartReader:
    """Inspect one bounded prefix on demand, outside the failover byte checks."""

    def __init__(self, response, bounds, entry, log):
        self.response = response
        self.bounds = bounds
        self.entry = entry
        self.log = log
        self.pending = None

    def __getattr__(self, name):
        return getattr(self.response, name)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.response.close()

    def _prefix(self):
        start, end, size = self.bounds
        data = bytearray()

        def fill(count):
            count = min(count, end - start + 1)
            while len(data) < count:
                part = self.response.read(count - len(data))
                if not part:
                    break
                data.extend(part)

        saved = getattr(self.entry, 'sony_correction', None)
        if saved and saved[0] == size:
            patch = saved[1]
            fill(patch[0] + len(patch[1]) - start)
        elif start == 0:
            fill(16384)
            if _CONFIG not in data:
                return data
            fill(_LIMIT)
            patch = correction(data)
            if patch:
                self.entry.sony_correction = size, patch
        else:
            return data
        if patch:
            pos, old, new = patch
            left, right = max(0, start - pos), min(len(old), start + len(data) - pos)
            index = pos + left - start
            if left < right and data[index:index + right - left] == old[left:right]:
                data[index:index + right - left] = new[left:right]
                if self.log and not saved:
                    self.log('Corrected Sony H.264 opening field references before decoding')
        return data

    def read(self, amount=-1):
        if amount == 0:
            return b''
        if self.pending is None:
            self.pending = io.BytesIO(self._prefix())
        if self.pending is False:
            return self.response.read(amount)
        prefix = self.pending.read(amount)
        if self.pending.tell() == self.pending.getbuffer().nbytes:
            self.pending = False
        if amount is None or amount < 0:
            return prefix + self.response.read(amount)
        if len(prefix) == amount:
            return prefix
        return prefix + self.response.read(amount - len(prefix))

    def readinto(self, target):
        data = self.read(len(target))
        target[:len(data)] = data
        return len(data)


def install_sony_playback(server, log=None):
    """Wrap SC Helper after server failover and before cancellation tracking."""
    from server_failover import _bounds

    original = server.RequestHandlerClass
    registry = getattr(original, '_sc_stream_registry', None)
    if registry is None or getattr(original, '_sc_sony_playback', False):
        return
    upstream = '_open_upstream_with_fallback' if hasattr(original, '_open_upstream_with_fallback') else '_ouf'
    if not hasattr(original, upstream):
        return

    class SonyHandler(original):
        _sc_sony_playback = True

        def _sony_open(self, session, headers):
            response = getattr(super(), upstream)(session, headers)
            path = urlsplit(self.path).path
            if response is None or self.command != 'GET' or not path.startswith('/stream/'):
                return response
            handle = path[len('/stream/'):]
            entry = registry.get(handle)
            bounds = _bounds(response)
            if not entry or not bounds or bounds[0] >= _LIMIT:
                return response
            if bounds[0] and not getattr(entry, 'sony_correction', None):
                return response
            if not _current(handle):
                return response
            return _StartReader(response, bounds, entry, log)

    setattr(SonyHandler, upstream, SonyHandler._sony_open)
    server.RequestHandlerClass = SonyHandler
