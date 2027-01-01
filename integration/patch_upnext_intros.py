"""Pass verified Stream Cinema opening markers to the unmodified Up Next player."""

from .last_seen_timing_patch import replace_once


MARKER = '# SC Up Next intro markers v1'
SIGNAL = '            upnext_signal(ADDON_ID, upnext_data)\n'
RESET = '        self._active_playback_context = json_data\n'
CHECK = "        if get_setting_as_bool('plugin.show.skip.button') and self.isSkipTime():\n"
REPEAT = '            if self.skipped_item == self.my_id and self.skip_start is False:\n'
METHODS = '''    # SC Up Next intro markers v1
    def _auto_intro(self):
        """Use only the opening of this resolved episode, never its credits."""
        start, end = self.skip_time_start, self.skip_time_end
        if type(start) not in (int, float) or type(end) not in (int, float):
            return None
        try:
            episode = self.item['info'].get('episode')
            if not episode or int(episode) <= 0 or not 0 <= start < end < self.getTotalTime():
                return None
            if not get_setting_as_bool('plugin.show.skip.button'):
                return None
            if not get_cond_visibility('System.HasAddon(service.upnext)'):
                return None
            import xbmcaddon
            upnext = xbmcaddon.Addon('service.upnext')
            if upnext.getSettingBool('disableNextUp'):
                return None
            if not upnext.getSettingBool('bingeMode'):
                if not (upnext.getSettingBool('enableSkipSegments') and upnext.getSettingBool('autoSkipIntro')):
                    return None
                if int(episode) == 1 and upnext.getSettingBool('playFirstIntro'):
                    return None
            return {'kind': 'intro', 'start': start, 'end': end}
        except (ImportError, RuntimeError, TypeError, ValueError, OverflowError, KeyError, AttributeError):
            return None

'''
SEND = '''            intro = self._auto_intro()
            if intro:
                upnext_data['skip_segments'] = [intro]
''' + SIGNAL + '''            self._intro_handled = bool(intro)
'''
GUARD = '''        if (not getattr(self, '_intro_handled', False)
                and get_setting_as_bool('plugin.show.skip.button') and self.isSkipTime()):
'''
FALLBACK = '''            # No next episode, or duration was not available at AV start.
            if not self.skip_start and self._auto_intro():
                self.skipStart()
                self._intro_handled = True
            elif self.skipped_item == self.my_id and self.skip_start is False:
'''


def transform_player(source):
    """Keep the per-device player, including the optional next-episode preload."""
    newline = '\r\n' if '\r\n' in source else '\n'
    text = source.replace('\r\n', '\n')
    reset = RESET + '        self._intro_handled = False\n'
    if MARKER in text:
        if all(text.count(chunk) == 1 for chunk in (METHODS, SEND, reset, GUARD, FALLBACK)):
            return source
        raise ValueError('Incomplete intro integration')
    for old, new in ((RESET, reset), (SIGNAL, SEND), (CHECK, GUARD), (REPEAT, FALLBACK),
                     ('    def isSkipTime(self):\n', METHODS + '    def isSkipTime(self):\n')):
        text = replace_once(text, old, new)
    compile(text, 'resources/lib/services/player.py', 'exec')
    return text.replace('\n', newline)
