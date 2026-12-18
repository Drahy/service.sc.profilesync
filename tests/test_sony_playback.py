import json
from types import SimpleNamespace

import pytest

from integration import sc_sony_playback as sony


def fixture():
    state = SimpleNamespace(playing=True, position=0., now='first', waits=0, stop=False,
                            blocked=False, caching=False, canseek=True, speed=1, episode=True,
                            decoder='amc-h264(S)', file='http://127.0.0.1:123/stream/first',
                            height=1080, codec='h264', fps='25.000', scan='p', fill='40',
                            seeks=[], last_handle=None)

    def wait(seconds):
        state.waits += 1
        state.position += seconds
        return state.stop

    def condition(value):
        if value == 'VideoPlayer.Content(episodes)':
            return state.episode
        return (state.caching and 'Player.Caching' in value
                or state.blocked and 'Player.HasPerformedSeek(5)' in value)

    state.getCondVisibility = condition
    state.getInfoLabel = lambda key: {'Player.Process(videodecoder)': state.decoder,
                                      'Player.Process(videoscantype)': state.scan,
                                      'Player.CacheLevel': state.fill,
                                      'Player.Process(videofps)': state.fps}[key]
    state.isPlayingVideo = lambda: state.playing
    state.getPlayingFile = lambda: state.file
    state.getTime = lambda: state.position
    state.seekTime = state.seeks.append
    state.waitForAbort = wait
    state.abortRequested = lambda: state.stop
    state.executeJSONRPC = lambda req: json.dumps({
        'result': {'canseek': state.canseek, 'speed': state.speed,
                   'currentvideostream': {'codec': state.codec, 'height': state.height}}})
    state.check = lambda: sony.refresh(state, state, state, 123, lambda: state.now)
    return state


@pytest.mark.parametrize('url', ['http://127.0.0.1:123/stream/first',
                                 'plugin://plugin.video.stream-cinema/?sc_next_resume=31'])
def test_refresh_does_not_skip_or_rewind_and_runs_once_per_handle(url):
    p = fixture()
    p.file = url
    assert p.check()
    assert not p.check()
    assert p.seeks == [p.position] and 4 <= p.position <= 4.25


@pytest.mark.parametrize('field,value', [
    ('canseek', False), ('speed', 0), ('stop', True), ('blocked', True),
    ('position', 193.5), ('episode', False), ('decoder', 'ff-h264'), ('playing', False),
    ('file', 'http://127.0.0.1:123/webshare/first'), ('now', 'different'),
    ('file', 'http://127.0.0.1:234/stream/first'), ('caching', True),
    ('height', 720), ('codec', 'hevc'), ('fps', '23.976'), ('scan', 'i'),
    ('fill', '4'), ('fill', ''), ('position', 5.2),
])
def test_skip_ineligible_players(field, value):
    p = fixture()
    setattr(p, field, value)
    assert not p.check() and not p.seeks
    assert p.waits <= 40


def test_refresh_waits_for_data_and_continuous_progress_after_a_stall():
    p = fixture()
    original = p.waitForAbort

    def wait(seconds):
        original(seconds)
        p.caching = 3 <= p.position <= 5
        p.fill = '3' if p.position < 7.5 else '8%'
        return False

    p.waitForAbort = wait
    assert p.check() and p.seeks == [7.5]


def test_frozen_clock_never_triggers_a_wall_time_refresh():
    p = fixture()
    p.position = 3.75
    p.getTime = lambda: 4.0
    assert not p.check() and not p.seeks and p.waits == 40


@pytest.mark.parametrize('field,value', [
    ('position', 34), ('position', 0), ('now', 'second'), ('blocked', True),
    ('stop', True), ('playing', False), ('speed', 0), ('decoder', 'ff-h264'),
])
def test_transition_or_intervention_during_the_longer_start_window(field, value):
    p = fixture()
    original = p.waitForAbort

    def wait(seconds):
        original(seconds)
        if p.waits == 14:
            setattr(p, field, value)
        return p.stop

    p.waitForAbort = wait
    assert not p.check() and not p.seeks


def test_user_seek_or_new_episode_during_check_cancels_the_action():
    for field, value in (('blocked', True), ('position', 57), ('now', 'second')):
        p = fixture()
        p.position = 1
        original = p.executeJSONRPC

        def intervene(req):
            if p.waits >= 12:
                setattr(p, field, value)
            return original(req)

        p.executeJSONRPC = intervene
        assert not p.check() and not p.seeks
