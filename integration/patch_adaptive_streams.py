"""Apply the bandwidth policy to the reviewed Stream Cinema and SC Helper files."""

from pathlib import Path


BASE = Path(__file__).parent
MARKER = '# SC adaptive streams v1'


def transform(name, source):
    newline = '\r\n' if '\r\n' in source else '\n'
    text = source.replace('\r\n', '\n')

    def replace(original, replacement):
        nonlocal text
        if text.count(original) != 1:
            raise ValueError('Unrecognized %s signature: %s' % (name, original.splitlines()[0]))
        text = text.replace(original, replacement)

    if name == 'server_failover':
        expected = (BASE / 'sc_server_failover.py').read_text(encoding='utf-8')
        original = expected[:expected.index('def _signal_edge(')] + expected[expected.index('class _TemporaryFailure'):]
        original = original.replace('                        _signal_edge(handle, entry.server)\n', '')
        if text not in (original, expected):
            raise ValueError('Unrecognized server failover revision')
        text = expected
    elif name == 'item':
        policy = (BASE / 'sc_adaptive_streams.py').read_text(encoding='utf-8')
        body = '\n\n' + MARKER + '\n' + policy[policy.index('class SCAdaptive:'):]
        if MARKER in text:
            if not text.endswith(body):
                raise ValueError('Unexpected bandwidth policy')
            return source
        if '    def _select_automatic(self):' not in text:
            # SC installations with the optional Up Next preview already have this split.
            anchor = '        self.stream_prefs = {}\n        stream_prefs_json = home_win.getProperty(SC.STREAM_FILTER_PREFS)'
            replace(anchor, '        return self._select_automatic()\n\n    def _select_automatic(self):\n' + anchor)
        anchor = '            sel = list(score.keys())[0]\n'
        replace(anchor, anchor + """            sel = SCAdaptive.choose(
                self.streams, score, sel, (lang1, lang2),
                get_setting_as_int('stream.adv.speedtest'), get_setting_as_int('stream.max.bitrate'),
                getattr(self, '_adaptive_source', None))
            if sel is None:
                return
""")
        anchor = '            self.selected = self.streams[sel]\n'
        replace(anchor, anchor + "            self._adaptive_auto = True\n")
        anchor = "        home_win.setProperty(SC.SELECTED_ITEM, '{}'.format(dumps(self.selected)))"
        replace(anchor, anchor + "\n        SCAdaptive.arm(home_win, url, getattr(self, '_adaptive_auto', False))")
        text += body
    elif name == 'player':
        if MARKER in text:
            return source
        anchor = 'from resources.lib.gui.item import SCUpNext\n'
        replace(anchor, anchor + MARKER + '\nfrom resources.lib.gui.item import SCAdaptive\n')
        anchor = '        self.total_time = self.getTotalTime()\n'
        replace(anchor, anchor + '        SCAdaptive.tick(self)\n')
        anchor = '        self._active_playback_context = None\n'
        if '        self._next_plan = None\n        self.current_time = 0\n' in text:
            anchor += '        self._next_plan = None\n'
        anchor += '        self.current_time = 0\n'
        replace(anchor, '        self._adaptive_state = None\n' + anchor)
    else:
        raise ValueError(name)
    compile(text, name, 'exec')
    return text.replace('\n', newline)


def prepare(original, output):
    original, output = Path(original), Path(output)
    if original.resolve() == output.resolve():
        raise ValueError('Preserve the original directory')
    result = {}
    for key in ('item', 'player', 'server_failover'):
        name = key + '.py'
        result[name] = transform(key, (original / name).read_bytes().decode('utf-8'))
    output.mkdir(exist_ok=True, parents=True)
    for name, value in result.items():
        (output / name).write_bytes(value.encode('utf-8'))


if __name__ == '__main__':
    import sys
    prepare(*sys.argv[1:])
