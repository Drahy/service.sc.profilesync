"""Save local Last Seen presentation data after confirmed playback."""

MARKER = '# SC offline history metadata v1'


def transform(source):
    newline = '\r\n' if '\r\n' in source else '\n'
    source = source.replace('\r\n', '\n')
    if MARKER in source:
        return source.replace('\n', newline)
    old = '                save(tracker, List, self.movie, info.get(\'season\'), info.get(\'episode\'), remember)\n'
    new = old + '''                # SC offline history metadata v1
                try:
                    from resources.lib.common import resume_browse
                    resume_browse.remember_playback_metadata(self.item, tracker.target, Storage)
                except Exception:
                    debug('Could not save local Last Seen presentation metadata')
'''
    if source.count(old) != 1:
        raise ValueError('Incompatible Stream Cinema playback history integration')
    result = source.replace(old, new, 1)
    compile(result, 'player.py', 'exec')
    return result.replace('\n', newline)
