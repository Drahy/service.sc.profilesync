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
_LEAD = len(_SPS).to_bytes(4, 'big') + _SPS + len(_PPS).to_bytes(4, 'big') + _PPS
_FIRST_NAL = _LEAD[:5]
_MAX_ELEMENT = 1024 * 1024  # per Tracks element or candidate picture, not per file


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


def _track_number(payload):
    track = None
    for kind, a, b in _elements(payload, 0, len(payload)):
        if kind != 0xae:
            continue
        fields = {k: payload[i:j] for k, i, j in _elements(payload, a, b)
                  if k in (0x83, 0xd7, 0x86, 0x63a2, 0x6d80)}
        if fields.get(0x83) == b'\x01':
            _check(track is None and 0x6d80 not in fields
                   and fields.get(0x86) == b'V_MPEG4/ISO/AVC'
                   and fields.get(0x63a2) == _CONFIG)
            _check(0 < len(fields[0xd7]) <= 8)
            track = int.from_bytes(fields[0xd7], 'big')
    _check(track)
    return track


def _header(pos, end):
    """Ask the reader for just the EBML ID and size, at most 4 + 8 bytes."""
    raw = yield pos, min(12, end - pos)
    tag, size_at = _vint(raw, 0, True)
    size, start = _vint(raw, size_at)
    start += pos
    _check(tag != 0xbf and start + size <= end)
    return tag, start, start + size


def _scan(found):
    """Follow EBML offsets in order. Never search compressed bytes for signatures."""
    tag, _, pos = yield from _header(0, 1 << 60)
    _check(tag == 0x1a45dfa3)
    while True:
        tag, start, pos = yield from _header(pos, 1 << 60)
        if tag == 0x18538067:
            break
        _check(tag == 0xec)
    end, pos = pos, start
    track = None
    opening = _Opening()
    while pos < end:
        tag, start, pos = yield from _header(pos, end)
        if tag == 0x1654ae6b:
            _check(track is None and pos - start <= _MAX_ELEMENT)
            track = _track_number((yield start, pos - start))
        if tag != 0x1f43b675:
            opening.reset()
            continue
        _check(track and start < pos)
        cursor = start
        while cursor < pos:
            kind, a, cursor = yield from _header(cursor, pos)
            _check(kind != 0xa0)  # A BlockGroup can change the codec state.
            if kind != 0xa3:
                continue
            head = yield a, min(16, cursor - a)
            number, header = _vint(head, 0)
            if number != track:
                continue
            _check(header + 3 < cursor - a and not head[header + 2] & 6)
            a += header + 3
            # A fresh splice must start with this encoder's exact SPS packet.
            # Ordinary pictures cost only their block header, no payload copy.
            starts = head[header + 3:].startswith(_FIRST_NAL)
            if not opening.active:
                if not starts or cursor - a < len(_LEAD) or (yield a, len(_LEAD)) != _LEAD:
                    continue
            if cursor - a > _MAX_ELEMENT:
                opening.reset()
                continue
            picture = yield a, cursor - a
            patch = opening.feed(picture, starts)
            del picture
            if patch:
                offset, old, new = patch
                found((a + offset, old, new))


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


class _Opening:
    """Track paired fields from a verified reset to the first weighted B picture."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.active = False
        self.references = 0
        self.next_frame = None
        self.weighted = None

    def feed(self, data, starts):
        try:
            return self._picture(data, starts)
        except (ValueError, IndexError):
            # Reject the entire candidate. Only a fresh verified IDR can restart it.
            self.reset()
            return None

    def _picture(self, data, starts):
        units = _units(data, 0, len(data))
        kinds = [t for t, _, _ in units if t != 6]
        initial = starts and kinds == [7, 8, 5, 1]
        recovery = self.weighted == 5 and kinds == [7, 8, 1, 1]
        if initial:
            self.reset()
            self.active = True
        _check(self.active)
        if initial or recovery:
            _check(units[0][0] == 7 and units[1][0] == 8)
            _check(data[units[0][1]:units[0][2]] == _SPS)
            _check(data[units[1][1]:units[1][2]] == (_PPS if initial else _WEIGHTED))
        elif self.weighted:
            _check(kinds == [1, 1])
        else:
            _check(kinds in ([1, 1], [1, 1, 8]))

        expected = 2 if initial else self.weighted or 0
        fields = [(a, b) for kind, a, b in units if kind in (1, 5)]
        disposable = not expected and data[fields[0][0]] == 0x01
        for bottom, (a, b) in enumerate(fields):
            bits = _Bits(data, a, b)
            idr = initial and not bottom
            _check(bits.take(8) == (0x65 if idr else 0x01 if disposable else 0x41))
            _check(bits.ue() == 0)
            typ = bits.ue()
            _check(bits.ue() == 0)
            frame = bits.take(9)
            _check(bits.take(2) == 2 + bottom)
            if idr:
                self.next_frame = frame
                _check(bits.ue() == 24000)
            _check(frame == self.next_frame)
            bits.take(8)  # pic_order_cnt_lsb
            _check(typ == (7 if recovery and not bottom else expected))
            if self.weighted and not bottom:
                offset, pair = bits.marking(typ)
                if typ in (5, 7):
                    _check(pair == (2, 1))
                else:
                    # N-7 predates the IDR, N-4 is available, and the next
                    # B picture (N+2) will no longer refer before the IDR.
                    _check(pair == (14, 13) and self.references < 7 <= self.references + 2)
                    target = a, offset

        # A non-reference pair does not consume a frame_num. Both fields
        # and the following reference must agree, including at the wrap.
        if not disposable:
            self.next_frame = (frame + 1) % 512
            self.references += 1
        if self.weighted == 6:
            self.reset()
            return _correction(data, *target)
        if self.weighted == 5:
            self.weighted = 6
        elif kinds[-1] == 8:
            _check(units[-1][0] == 8 and data[units[-1][1]:units[-1][2]] == _WEIGHTED)
            self.weighted = 5
        elif self.references >= 6:
            self.reset()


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


class _Inspector:
    def __init__(self):
        self.patches = []
        self.walk = _scan(self.patches.append)
        self.request = next(self.walk)

    def through(self, stop, take):
        """Inspect only elements starting in the bytes about to be delivered."""
        try:
            while self.request[0] < stop:
                start, length = self.request
                data = take(start, length)
                _check(len(data) == length)
                self.request = self.walk.send(data)
            return True
        except (ValueError, KeyError, IndexError, StopIteration):
            return False


def correction(data):
    """Report the first verified patch using the same parser as the proxy."""
    inspector = _Inspector()
    inspector.through(len(data), lambda pos, n: data[pos:pos + n])
    return inspector.patches[0] if inspector.patches else None


def _current(handle):
    import xbmcgui

    try:
        session = xbmcgui.Window(10000).getProperty('SC.helper.proxy_session')
        return json.loads(session).get('session_id') == handle
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return False


def _resume(entry, bounds):
    saved = getattr(entry, 'sony_continuation', None)
    if saved and saved[:2] == (bounds[2], bounds[0]):
        entry.sony_continuation = None
        return saved[2:]
    return None


class _StreamReader:
    """Follow sequential requests without preloading the recording or issuing new GETs."""

    def __init__(self, response, bounds, entry, log, continuation=None):
        self.response = response
        self.position, self.end, self.size = bounds
        self.entry = entry
        self.log = log
        self.pending = bytearray()
        self.inspector, self.tail = continuation or (_Inspector() if not self.position else None, b'')
        # A fresh full stream must prove each patch again. Only byte-range
        # replays may reuse a previous result, subject to the original bytes.
        size, patches = getattr(entry, 'sony_corrections', (None, ()))
        self.apply = []
        if size == self.size and (self.position or self.end + 1 < self.size):
            self.apply = [p for p in patches if p[0] <= self.end and p[0] + len(p[1]) > self.position]

    def __getattr__(self, name):
        return getattr(self.response, name)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.response.close()

    def _remember(self, patch):
        # A range that stopped inside a marking could already have delivered
        # part of it. Never apply only the second half of a new correction.
        if patch[0] < self.position:
            return
        size, patches = getattr(self.entry, 'sony_corrections', (None, ()))
        if size != self.size:
            patches = ()
        if patch not in self.apply:
            self.apply.append(patch)
        if patch not in patches:
            self.entry.sony_corrections = self.size, patches + (patch,)
            if self.log:
                self.log('Corrected Sony H.264 opening field references before decoding')

    def _fill(self, needed):
        needed = min(needed, self.end + 1 - self.position)
        while len(self.pending) < needed:
            part = self.response.read(needed - len(self.pending))
            if not part:
                break
            self.pending.extend(part)

    def _take(self, pos, count):
        start = pos - self.position
        stop = start + count
        _check(start >= -len(self.tail))
        self._fill(stop)
        data = self.pending[max(0, start):max(0, stop)]
        if start < 0:
            data = self.tail[len(self.tail) + start:len(self.tail) + min(0, stop)] + data
        if len(data) < count and pos + len(data) == self.end + 1 < self.size:
            # The generator is still waiting for this element. Keep only the
            # unfinished part, not the response, socket or already scanned bytes.
            self.entry.sony_continuation = self.size, self.end + 1, self.inspector, data
        return data

    def read(self, amount=-1):
        if amount == 0:
            return b''
        if not self.inspector and not self.pending and not self.apply:
            return self.response.read(amount)
        if amount is None or amount < 0:
            self.pending.extend(self.response.read(amount))
            amount = len(self.pending)
        else:
            self._fill(amount)
        count = min(amount, len(self.pending))
        stop = self.position + count
        if self.inspector and count:
            more = self.inspector.through(stop, self._take)
            self.tail = b''
            for patch in self.inspector.patches:
                self._remember(patch)
            self.inspector.patches.clear()
            if not more:
                self.inspector = None
            elif stop == self.end + 1 < self.size:
                self.entry.sony_continuation = self.size, stop, self.inspector, b''

        if self.apply:
            for pos, old, new in self.apply:
                left, right = max(0, self.position - pos), min(len(old), stop - pos)
                index = pos + left - self.position
                if left < right and self.pending[index:index + right - left] == old[left:right]:
                    self.pending[index:index + right - left] = new[left:right]
            self.apply = [p for p in self.apply if p[0] + len(p[1]) > stop]
        result = bytes(memoryview(self.pending)[:count])
        del self.pending[:count]
        self.position = stop
        return result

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
            if not entry or not bounds or not _current(handle):
                return response
            continuation = _resume(entry, bounds)
            if bounds[0] and not continuation:
                size, patches = getattr(entry, 'sony_corrections', (None, ()))
                if size != bounds[2] or not any(p <= bounds[1] and p + len(b) > bounds[0] for p, b, _ in patches):
                    return response
            return _StreamReader(response, bounds, entry, log, continuation)

    setattr(SonyHandler, upstream, SonyHandler._sony_open)
    server.RequestHandlerClass = SonyHandler
