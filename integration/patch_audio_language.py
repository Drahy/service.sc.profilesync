"""Replace only the reviewed Stream Cinema startup audio selector."""

import hashlib


MARKER = '# SC file audio languages v1'
ORIGINAL = '7ebe6a8f4b58e3e6fd72eb37789ad6bf60ca85ee57d0759920d146e9a7ee970f'


def transform(source):
    if MARKER in source:
        return source
    newline = '\r\n' if '\r\n' in source else '\n'
    source = source.replace('\r\n', '\n')
    start = source.index('            audio = self.getAvailableAudioStreams()')
    end = source.index('    def onAVStarted(self):', start)
    if hashlib.sha256(source[start:end].encode('utf-8')).hexdigest() != ORIGINAL:
        raise ValueError('Unrecognized Stream Cinema audio selector')

    # Keep the existing per-title, parental and normal preference lookup.
    prefs = source.index("            lang1 = get_setting('stream.lang1')", start)
    after = source.index('\n', source.index('            force_lang = plf.get(self.my_id)', prefs))
    result = source[:start] + source[prefs:after] + '''

            # SC file audio languages v1
            try:
                from resources.lib.kodiutils import jsonrpc
                from resources.lib.services.audio_language import apply_audio_policy
                selected = apply_audio_policy(
                    self, json_data, (force_lang, lang1, lang2), linfo, jsonrpc, Monitor())
                if selected is not None:
                    debug('Selected startup audio stream {}'.format(selected))
            except Exception:
                debug('Could not select startup audio')

''' + source[end:]
    compile(result, 'player.py', 'exec')
    return result.replace('\n', newline)
