"""Apply the optional preload hooks to a reviewed SC installation."""

from pathlib import Path


def transform(name, source):
    newline = '\r\n' if '\r\n' in source else '\n'
    text = source.replace('\r\n', '\n')
    marker = '# SC next episode preload v1'
    if marker in text:
        return source

    def change(old, new):
        nonlocal text
        if text.count(old) != 1:
            raise ValueError(f'Unexpected {name} integration point: {old.splitlines()[0]}')
        text = text.replace(old, new)

    if name == 'player':
        change("            upnext_signal(ADDON_ID, upnext_data)", """            upnext_signal(ADDON_ID, upnext_data)
            # SC next episode preload v1
            self._next_plan = (self._active_playback_context, play_info['url'],
                               upnext_data.get('notification_offset'))""")
        change("        self.total_time = self.getTotalTime()\n        if self._progress_tracker", """        self.total_time = self.getTotalTime()
        if getattr(self, '_next_plan', None):
            from resources.lib.common import next_queue
            next_queue.tick(self)
        if self._progress_tracker""")
        change("        self._active_playback_context = None\n        self.current_time = 0\n        self.ids", """        self._active_playback_context = None
        self._next_plan = None
        self.current_time = 0
        self.ids""")
    elif name == 'item':
        # The preview uses the same filtering and scoring but never runs a speed
        # test, builds playback list items, or shows a stream picker.
        old = '        self.stream_prefs = {}\n        stream_prefs_json = home_win.getProperty(SC.STREAM_FILTER_PREFS)'
        change(old, """        # SC next episode preload v1
        return self._select_automatic()

    @classmethod
    def preview_stream(cls, streams, metadata):
        preview = cls.__new__(cls)
        preview.params = {}
        preview.data = metadata or {}
        preview.streams = list(streams)
        preview.selected = None
        preview._select_automatic()
        return preview.selected

    def _select_automatic(self):
""" + old)
        change("                url = kr.resolve_via_proxy(ident, get_setting('stream.adv.speedtest.best_server') or None)", """                extra = {}
                if self.params.get('sc_next_resume') and home_win.getProperty('SC.next_buffer.port'):
                    from resources.lib.common.next_queue import use_key
                    key = use_key(self.params, self.selected)
                    if key:
                        extra['next_key'] = key
                url = kr.resolve_via_proxy(ident, get_setting('stream.adv.speedtest.best_server') or None, **extra)""")
    elif name == 'kraska':
        change('    def resolve_via_proxy(self, ident, server=None, retry_count=0, background=False):',
               '    def resolve_via_proxy(self, ident, server=None, retry_count=0, background=False, next_key=None):')
        change('            resp = Http.get(proxy_url, timeout=PROXY_TIMEOUT)', """            # SC next episode preload v1
            extra = {'headers': {'X-SC-Next-Use': next_key}} if next_key and not retry_count else {}
            resp = Http.get(proxy_url, timeout=PROXY_TIMEOUT, **extra)""")
    elif name == 'service':
        change('    session_manager.close_all_upstreams()', '''    if hasattr(server, '_clear_next_buffer'):
            server._clear_next_buffer()
        session_manager.close_all_upstreams()''')
        change("    from server_failover import install_server_failover", """    # SC next episode preload v1
    from next_buffer import install_next_buffer
    install_next_buffer(server, _log_head)
    from server_failover import install_server_failover""")
        change("        xbmcgui.Window(10000).setProperty('sc.helper.port', str(port))", """        xbmcgui.Window(10000).setProperty('sc.helper.port', str(port))
        xbmcgui.Window(10000).setProperty('SC.next_buffer.port', str(port))""")
        change("                xbmcgui.Window(10000).clearProperty('sc.helper.port')", """                xbmcgui.Window(10000).clearProperty('sc.helper.port')
                xbmcgui.Window(10000).clearProperty('SC.next_buffer.port')""")
    else:
        raise ValueError(name)
    compile(text, name, 'exec')
    return text.replace('\n', newline)


def prepare(original, output):
    """Prepare a separate directory from the four installed source files."""
    base = Path(__file__).parent
    original, output = Path(original), Path(output)
    if original.resolve() == output.resolve():
        raise ValueError('Keep the original files separate')
    result = {}
    for name in ('player', 'item', 'kraska', 'service'):
        data = (original / (name + '.py')).read_bytes().decode('utf-8')
        result[name] = transform(name, data)
    for name in ('next_queue', 'next_buffer'):
        result[name] = (base / ('sc_' + name + '.py')).read_text(encoding='utf-8')
    output.mkdir(exist_ok=True, parents=True)
    for name, value in result.items():
        compile(value, name, 'exec')
        (output / (name + '.py')).write_bytes(value.encode('utf-8'))


if __name__ == '__main__':
    import sys
    prepare(*sys.argv[1:])
