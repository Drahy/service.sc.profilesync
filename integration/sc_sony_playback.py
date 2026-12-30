"""Repair a broken PAFF H.264 splice before Kodi feeds the Sony decoder."""

from array import array
from bisect import bisect_left
import io
import json
import threading
from types import SimpleNamespace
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


def _scan(reader):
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
    opening = reader.opening
    origin = 0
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
            starts = head[header + 3:].startswith(_FIRST_NAL)
            if starts and cursor - a >= len(_LEAD):
                starts = (yield a, len(_LEAD)) == _LEAD
                if starts:
                    origin = 0  # Never carry a frame number offset across resets.
            if not (opening.active or starts or origin):
                continue
            if cursor - a > _MAX_ELEMENT:
                opening.reset()
                origin = 0
                continue
            picture = yield a, cursor - a
            if origin:
                try:
                    reader.numbers.extend(_following(picture, a, origin))
                except (ValueError, IndexError):
                    origin = 0  # Unknown parameter sets or field layout.
            else:
                verified = opening.feed(picture, starts, a)
                if verified:
                    # No late edits if the first field went out in a prior range.
                    if reader.normalize and opening.paired and opening.first >= reader.position:
                        origin = opening.origin
                        reader.numbers.extend(opening.numbers)
                        reader.patches.extend(opening.releases)
                    elif len(opening.releases) == 1:
                        reader.patches.extend(opening.releases)
                    opening.reset()
            del picture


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

    def _weighted_lists(self, is_b, neutral=False):
        if is_b:
            self.take()  # direct_spatial_mv_pred_flag
        # Record where the default list counts and chroma weights can be
        # made explicit without changing the predictions.
        count_at = self.pos
        _check(not self.take())  # default number of active references
        # Exactly two short-term list modifications on L0, none on L1.
        _check(self.take() and self.ue() == 0 and self.ue() == (5 if is_b else 3)
               and self.ue() == 0 and self.ue() == 0 and self.ue() == 3)
        if is_b:
            _check(not self.take())
        _check(self.ue() <= 7 and self.ue() <= (0 if neutral else 7))
        chroma = []
        for ref in range(4 if is_b else 2):
            for count in (2, 4):  # luma, chroma
                if neutral and count == 4 and ref < 2:
                    chroma.append(self.pos)
                    _check(not self.take())
                elif self.take():
                    for _ in range(count):
                        self.ue()
        return count_at, chroma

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

    def neutral_release(self, origin):
        """Remove two impossible releases without moving any coded picture bits."""
        # One B slice in this field: type 6 -> 1 (-2 bits). Explicit counts
        # (+6) and two default chroma weight/offset pairs (+16) replace the
        # two MMCO 1 commands (-20). Keep adaptive marking and its terminator.
        _check(self.bits[:15] == '010000011001111')
        count, (u, v) = self._weighted_lists(True, neutral=True)
        end = self.pos
        _check(self.take() and [self.ue() for _ in range(5)] == [1, 14, 1, 13, 0])
        n = (self.pos + 7) // 8
        s = self.bits
        frame = (int(s[15:24], 2) - origin) % 512
        neutral = '101010101'  # flag, signed (1, 0) twice, denominator zero
        out = (s[:9] + '0101' + format(frame, '09b') + s[24:count] + '1010010'
               + s[count + 1:u] + neutral + s[u + 1:v] + neutral + s[v + 1:end]
               + '11' + s[self.pos:n * 8])
        _check(len(out) == 8 * n)
        new = int(out, 2).to_bytes(n, 'big')
        _check(b'\x00\x00\x03' not in self.raw[:n + 2]
               and b'\x00\x00' not in new + self.raw[n:n + 2])
        return bytes(self.raw[:n]), new


def _number(bits, pos, origin):
    """Shift a 9-bit frame_num, preserving all other bits in the two bytes."""
    byte, shift = divmod(bits.pos, 8)
    frame = bits.take(9)
    if origin is None:
        origin = frame
    old = bytes(bits.raw[byte:byte + 2])
    delta = (frame ^ ((frame - origin) % 512)) << (7 - shift)
    new = (int.from_bytes(old, 'big') ^ delta).to_bytes(2, 'big')
    # In these single-slice fields the preceding PPS id ends in a one and
    # the next bit is field_pic_flag=1, so no escape byte can be introduced.
    return frame, (pos + byte, old, new)


def _following(data, base, origin):
    """Validate a whole field pair before changing either field."""
    units = _units(data, 0, len(data))
    kinds = [t for t, _, _ in units if t != 6]
    _check(kinds in ([1, 1], [7, 8, 1, 1]))
    changes = []
    for kind, a, b in units:
        if kind in (7, 8):
            _check(data[a:b] == (_SPS if kind == 7 else _WEIGHTED))
        if kind != 1:
            continue
        bits = _Bits(data, a, b)
        _check(bits.take(8) in (0x01, 0x41) and bits.ue() == 0
               and bits.ue() in (0, 1, 2, 5, 6, 7) and bits.ue() == 0)
        frame, patch = _number(bits, base + a, origin)
        _check(bits.take(2) == 2 + len(changes))
        poc = bits.take(8)
        if changes:
            _check(frame == first and poc == (top + 1) % 256)
        else:
            first, top = frame, poc
        changes.append(patch)
    return changes


class _Opening:
    """Require the full run of invalid releases after a verified reset."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.active = False
        self.references = 0
        self.next_frame = None
        self.weighted = None
        self.first = self.origin = 0
        self.paired = True
        self.numbers = []
        self.releases = []

    def feed(self, data, starts, base):
        try:
            return self._picture(data, starts, base)
        except (ValueError, IndexError):
            # Reject the entire candidate. Only a fresh verified IDR can restart it.
            self.reset()
            return None

    def _picture(self, data, starts, base):
        units = _units(data, 0, len(data))
        kinds = [t for t, _, _ in units if t != 6]
        initial = starts and kinds == [7, 8, 5, 1]
        recovery = self.weighted == 5 and kinds == [7, 8, 1, 1]
        if initial:
            self.reset()
            self.active = True
            self.first = base
        _check(self.active)
        if base + len(data) - self.first > _MAX_ELEMENT:
            self.paired = False  # Only the original release fix can still apply.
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
            frame, number = _number(bits, base + a, None if idr else self.origin)
            _check(bits.take(2) == 2 + bottom)
            if idr:
                self.origin = self.next_frame = frame
                _check(bits.ue() == 24000)
            _check(frame == self.next_frame)
            poc = bits.take(8)
            if bottom:
                self.paired &= poc == (top + 1) % 256
            else:
                top = poc
            _check(typ == (7 if recovery and not bottom else expected))
            if typ == 6 and not bottom and (self.releases or self.references in (3, 4)):
                # For a two- or three-reference lead both initial B pictures
                # name missing pairs. Require both before committing either.
                old, new = bits.neutral_release(self.origin)
                self.releases.append((base + a, old, new))
                continue  # frame_num is included in the replacement above
            if self.origin and self.paired:
                self.numbers.append(number)
            if self.weighted and not bottom:
                offset, pair = bits.marking(typ)
                if typ in (5, 7):
                    _check(pair == (2, 1))
                else:
                    _check(pair == (14, 13) and self.references in (5, 6))
                    pos, old, new = _correction(data, a, offset)
                    self.releases.append((base + pos, old, new))

        # A non-reference pair does not consume a frame_num. Both fields
        # and the following reference must agree, including at the wrap.
        if not disposable:
            self.next_frame = (frame + 1) % 512
            self.references += 1
        if self.weighted == 6:
            if self.references >= 6:
                self.active = False
                return True
            self.weighted = 5
        elif self.weighted == 5:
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
    def __init__(self, normalize=False):
        self.normalize = normalize
        self.opening = _Opening()
        self.position = 0
        self.patches = []
        self.numbers = []
        self.walk = _scan(self)
        self.request = next(self.walk)

    def through(self, stop, take):
        """Inspect only elements starting in the bytes about to be delivered."""
        try:
            # Hold the first field only for this exact reset, only within a
            # bounded prefix of the same upstream request. Never issue a GET.
            while self.request[0] < stop or (
                    self.normalize and self.opening.active and self.opening.paired
                    and self.opening.first >= self.position
                    and sum(self.request) <= self.opening.first + _MAX_ELEMENT):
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
    if not saved or saved[0] != bounds[2]:
        return None
    size, position, inspector, tail = saved
    if inspector.normalize:
        # Keep the checkpoint available while Kodi makes isolated byte probes.
        if bounds[1] + 1 != size or not 0 < bounds[0] <= inspector.request[0]:
            return None
    elif position != bounds[0]:
        return None
    entry.sony_continuation = None
    return inspector, tail


class _NumberLog:
    """Compact per-stream index for seeks. Do not retain video or decoded frames."""

    def __init__(self, size):
        self.size = size
        self.positions = array('Q')
        self.words = bytearray()

    def add(self, changes):
        for pos, old, new in changes:
            if not self.positions or self.positions[-1] < pos:
                self.words.extend(old + new)
                self.positions.append(pos)

    def range(self, start, stop, count=None):
        end = len(self.positions) if count is None else count
        for i in range(bisect_left(self.positions, max(0, start - 1), 0, end),
                       bisect_left(self.positions, stop, 0, end)):
            j = i * 4
            yield self.positions[i], self.words[j:j + 2], self.words[j + 2:j + 4]


class _StreamReader:
    """Follow sequential requests without preloading the recording or issuing new GETs."""

    def __init__(self, response, bounds, entry, log, continuation=None):
        self.response = response
        self.position, self.end, self.size = bounds
        self.entry = entry
        self.log = log
        self.pending = bytearray()
        # A finite probe can end halfway through a field. Do not start a
        # frame-number sequence unless the response runs to the end of the file.
        full = self.end + 1 == self.size
        self.inspector, self.tail = continuation or (
            _Inspector(full) if not self.position else None, b'')
        self.index = getattr(entry, 'sony_numbers', None)
        if self.index and self.index.size != self.size:
            self.index = None
        self.replay = self.index if self.position or not full else None
        self.known = len(self.index.positions) if self.replay else 0
        if not self.position and full:
            self.entry.sony_numbers = self.index = None
            self.entry.sony_continuation = None
            self.entry.sony_corrections = self.size, ()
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
        self.close()

    def close(self):
        if (self.inspector and self.inspector.normalize and self.position
                and self.position <= self.end and self.index is not None
                and self.entry.sony_numbers is self.index):
            # A seek may overlap buffered data. Replay the known bytes, then
            # continue from the last parsed block without scanning for markers.
            self.entry.sony_continuation = self.size, self.position, self.inspector, self.tail
            self.inspector = None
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
        if not self.inspector and not self.pending and not self.apply and not self.replay:
            return self.response.read(amount)
        if amount is None or amount < 0:
            self.pending.extend(self.response.read(amount))
            amount = len(self.pending)
        else:
            self._fill(amount)
        count = min(amount, len(self.pending))
        stop = self.position + count
        if self.inspector and count:
            self.inspector.position = self.position
            more = self.inspector.through(stop, self._take)
            self.tail = b''
            changes = self.inspector.numbers
            if changes:
                if not self.index:
                    self.entry.sony_numbers = self.index = _NumberLog(self.size)
                    if self.log:
                        self.log('Normalized Sony H.264 frame numbers from the verified reset')
                self.index.add(changes)
                self.apply.extend(p for p in changes if p[0] >= self.position)
                changes.clear()
            for patch in self.inspector.patches:
                self._remember(patch)
            self.inspector.patches.clear()
            if not more:
                self.inspector = None
            elif stop == self.end + 1 < self.size:
                self.entry.sony_continuation = self.size, stop, self.inspector, b''

        if self.replay:
            self.apply.extend(self.replay.range(self.position, stop, self.known))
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

    # The wake registry retains many old handles. Keep the replay index for
    # only the current playback, even during long Up Next sessions.
    active = None
    lock = threading.Lock()

    class SonyHandler(original):
        _sc_sony_playback = True

        def _sony_open(self, session, headers):
            nonlocal active
            response = getattr(super(), upstream)(session, headers)
            path = urlsplit(self.path).path
            if response is None or self.command != 'GET' or not path.startswith('/stream/'):
                return response
            handle = path[len('/stream/'):]
            entry = registry.get(handle)
            bounds = _bounds(response)
            if not entry or not bounds or not _current(handle):
                return response
            with lock:
                if active is None or active.source is not entry:
                    active = SimpleNamespace(source=entry)
                entry = active
                continuation = _resume(entry, bounds)
            if bounds[0] and not continuation:
                size, patches = getattr(entry, 'sony_corrections', (None, ()))
                index = getattr(entry, 'sony_numbers', None)
                has_numbers = (index and index.size == bounds[2]
                               and next(index.range(bounds[0], bounds[1] + 1), None))
                if not has_numbers and (size != bounds[2] or not any(
                        p <= bounds[1] and p + len(b) > bounds[0] for p, b, _ in patches)):
                    return response
            return _StreamReader(response, bounds, entry, log, continuation)

    setattr(SonyHandler, upstream, SonyHandler._sony_open)
    server.RequestHandlerClass = SonyHandler
