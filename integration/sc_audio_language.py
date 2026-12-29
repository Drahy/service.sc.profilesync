"""Select the startup audio track once per Stream Cinema playback context."""

_LANGUAGES = {
    'cs': ('cs', 'cz', 'ces', 'cze', 'czech', 'čeština'),
    'sk': ('sk', 'slk', 'slo', 'slovak', 'slovenčina'),
    'en': ('en', 'eng', 'english'),
    'hu': ('hu', 'hun', 'hungarian'),
    'de': ('de', 'deu', 'ger', 'german'),
}
_ALIASES = {alias: key for key, aliases in _LANGUAGES.items() for alias in aliases}


def _language(value):
    code = str(value or '').strip().lower().replace('_', '-').split('-')[0]
    if code in ('und', 'unknown', 'unk', 'undefined', 'zxx', 'mul'):
        return ''
    return _ALIASES.get(code, code)


def choose_audio(tracks, current, preferences, catalogue):
    """Return a Kodi stream index to change to, or None to keep the current track."""
    if len(tracks) < 2:
        return None
    indices = [track.get('index') for track in tracks]
    if (any(type(i) is not int or i < 0 for i in indices)
            or len(set(indices)) != len(indices)
            or (current.get('index') is not None and current['index'] not in indices)):
        return None

    # Catalogue entries are positional. Never pair them with a partial track list.
    aligned = (isinstance(catalogue, (list, tuple)) and len(catalogue) == len(tracks)
               and set(indices) == set(range(len(tracks))))
    candidates = []
    for track in tracks:
        index = track['index']
        active = current if index == current.get('index') else {}
        language = _language(track.get('language')) or _language(active.get('language'))
        if language:
            rank = 0
        else:
            # Only exact language names qualify. A title can also describe a codec.
            name = str(track.get('name') or active.get('name') or '').strip().lower()
            language = _ALIASES.get(name)
            rank = 1
            if not language and aligned:
                language = _language(catalogue[index])
                rank = 2
        if language:
            candidates.append((language, rank, index != current.get('index'), index))

    for preference in preferences:
        wanted = _language(preference)
        matches = [item for item in candidates if item[0] == wanted]
        if matches:
            _, _, change, index = min(matches)
            return index if change else None
    return None


def apply_audio_policy(player, context, preferences, catalogue, rpc, monitor):
    """Read Kodi's file metadata at AV start. Do not monitor later manual changes."""
    def still_playing():
        return (not monitor.abortRequested() and player.isPlayback()
                and player.win.getProperty('SC.play_item') == context)

    def query(method, **params):
        return rpc(method=method, params=params)['result']

    if not still_playing():
        return None
    try:
        video = next((p for p in query('Player.GetActivePlayers')
                      if p.get('type') == 'video'), None)
        if not video:
            return None
        # A few players publish their track list shortly after the AV event.
        initial = None
        for attempt in range(4):
            props = query('Player.GetProperties', playerid=video['playerid'],
                          properties=['audiostreams', 'currentaudiostream'])
            tracks = props.get('audiostreams') or []
            current = props.get('currentaudiostream') or {}
            index = current.get('index')
            if initial is None:
                initial = index
            elif index != initial:
                return None  # The user or another player action changed tracks.
            if (index is not None and any(t.get('index') == index for t in tracks)
                    and (len(tracks) > 1 or not catalogue or len(catalogue) == 1)):
                break
            if attempt < 3 and (monitor.waitForAbort(0.1) or not still_playing()):
                return None
    except (KeyError, TypeError, ValueError, RuntimeError):
        # Older Kodi interfaces can still provide ordered stream names.
        tracks = [{'index': i, 'name': name}
                  for i, name in enumerate(player.getAvailableAudioStreams())]
        current = {}

    index = choose_audio(tracks, current, preferences, catalogue)
    if index is not None and still_playing():
        player.setAudioStream(index)
        return index
    return None
