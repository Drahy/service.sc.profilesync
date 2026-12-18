"""Refresh the Android decoder once on affected Sony episode starts."""

import json
from urllib.parse import urlsplit


_BLOCKED = ('Player.Paused | Player.Seeking | Player.HasPerformedSeek(5) | '
            'Player.Forwarding | Player.Rewinding | Player.IsTempo')
_PROPERTIES = json.dumps({
    'jsonrpc': '2.0', 'id': 1, 'method': 'Player.GetProperties',
    'params': {'playerid': 1, 'properties': ['canseek', 'speed', 'currentvideostream']},
})


def _affected(kodi):
    # Both newly created and reused MediaCodec instances show the same fault.
    props = json.loads(kodi.executeJSONRPC(_PROPERTIES)).get('result', {})
    video = props.get('currentvideostream') or {}
    return (props.get('canseek') and props.get('speed') == 1
            and video.get('codec') == 'h264' and video.get('height') == 1080
            and kodi.getCondVisibility('VideoPlayer.Content(episodes)')
            and kodi.getInfoLabel('Player.Process(videodecoder)').lower() == 'amc-h264(s)'
            and kodi.getInfoLabel('Player.Process(videoscantype)').lower() == 'p'
            and float(kodi.getInfoLabel('Player.Process(videofps)').replace(',', '.')) == 25)


def _matches(player, handle, port):
    if not handle or not player.isPlayingVideo():
        return False
    playing = urlsplit(player.getPlayingFile())
    return ((playing.scheme, playing.hostname, playing.port, playing.path)
            == ('http', '127.0.0.1', port, '/stream/' + handle)
            or (playing.scheme, playing.netloc) == ('plugin', 'plugin.video.stream-cinema'))


def refresh(player, monitor, kodi, port, session):
    """Re-seek once at the running clock on manual and sequential starts."""
    handle = session()
    if handle == player.last_handle or not _matches(player, handle, port):
        return False
    player.last_handle = handle  # Also guard against callbacks during seek.
    for _ in range(12):
        if (monitor.waitForAbort(.2) or handle != session() or not _matches(player, handle, port)
                or kodi.getCondVisibility(_BLOCKED) or player.getTime() > 4):
            return False
        if player.getTime() < .25 or kodi.getCondVisibility('Player.Caching'):
            continue
        if (not _affected(kodi) or monitor.abortRequested()
                or handle != session() or not _matches(player, handle, port)
                or kodi.getCondVisibility(_BLOCKED + ' | Player.Caching')):
            return False
        position = player.getTime()
        if .25 <= position <= 4:
            player.seekTime(position)
            return True
        return False
    return False


def listen(monitor, port):
    """Keep the returned listener alive for the lifetime of the Kodi service."""
    import xbmc
    import xbmcgui

    def session():
        raw = xbmcgui.Window(10000).getProperty('SC.helper.proxy_session')
        return json.loads(raw).get('session_id') if raw else None

    class Listener(xbmc.Player):
        last_handle = None

        def onAVStarted(self):
            try:
                if refresh(self, monitor, xbmc, port, session):
                    xbmc.log('[service.sc.helper] Refreshed Sony H.264 decoder at current position',
                             xbmc.LOGINFO)
            except (OSError, RuntimeError, TypeError, ValueError, AttributeError):
                xbmc.log('[service.sc.helper] Sony decoder check unavailable', xbmc.LOGWARNING)

    return Listener()
