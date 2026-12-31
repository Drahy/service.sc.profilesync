import json
import sys
from types import SimpleNamespace as NS

import pytest

from integration.sc_adaptive_streams import SCAdaptive as Policy
from integration import sc_server_failover as helper


def stream(rate, lang='cz', duration=1369, fps=23.976, sid='two'):
    return dict(provider='kraska', sid=sid, bitrate=str(rate), quality='1080p',
                url='/ws2/fixture/' + sid, linfo=[lang],
                stream_info={'fps': fps, 'filename': 'sample.mkv', 'video': {'duration': duration},
                             'streams': [['ac3', 2, lang]]})


def original():
    return dict(stream(19500617, duration=1364, sid='one'), quality='4K', play_url='/Play/17/3/10')


def test_headroom_prefers_ranked_czech_stream_and_keeps_4k_when_possible():
    choices = [original(), stream(8000000, 'en'), stream(3533442), stream(2200000, 'cs')]
    scores = {0: 1248, 2: 1207, 3: 1164, 1: 706}
    choose = lambda speed, cap=50: Policy.choose(choices, scores, 0, ('cz', 'en'), speed, cap)
    assert choose(14324673) == 2
    assert choose(24375771) == 2
    assert choose(24375772) == 0
    assert choose(60000000, 12) == 2
    assert choose(1500000) == 3
    assert choose(None, 100) == 0
    assert choose(0, 10) == 2
    scores[2] = scores[3] = -1
    assert choose(14000000) == 0
    choices[0]['provider'] = 'webshare'
    assert choose(1500000) == 0


@pytest.mark.parametrize('bad', [
    stream(3533442, 'en'), stream(3533442, duration=1304), stream(3533442, fps=25),
    stream(3533442, sid='one'), stream(17000000), stream(0), dict(stream(3533442), provider='webshare'),
    dict(stream(3533442), url='https://invalid.invalid'), dict(stream(3533442), stream_info={}),
    dict(stream(3533442, 'en'), linfo=['cz']),
])
def test_unsuitable_replacements_are_excluded(bad):
    assert Policy.choose([bad], {0: 100}, 0, ('CZ', 'EN'), 50000000, 70, original()) is None


def test_replacement_is_always_a_real_reduction_even_with_a_fast_saved_test():
    choices = [original(), stream(19000000), stream(3533442)]
    scores = {0: 1248, 1: 1247, 2: 1207}
    assert Policy.choose(choices, scores, 0, ('cz', 'en'), 60000000, 70, original()) == 2
    assert Policy.choose(choices, scores, 0, ('cz', 'en'), 3000000, 70, original()) is None


def test_identity():
    metadata = {'id': '17', 'info': {'mediatype': 'episode', 'season': 3, 'episode': 10}}
    assert Policy.route_matches('/Play/17/3/10', metadata)
    assert not Policy.route_matches('/Play/17/3/11', metadata)
    assert not Policy.route_matches('/Play/170/3/10', metadata)
    assert not Policy.route_matches('/Play/17', metadata)
    assert Policy.route_matches('/Play/17', {'id': 17, 'info': {'mediatype': 'movie'}})
    assert not Policy.handle('https://invalid.invalid/stream/one', 42)
    assert not Policy.handle('http://127.0.0.1:42/stream/one/extra', 42)
    assert not Policy.handle('http://127.0.0.1:42/stream/one', 43)


def test_header_probe_requires_real_czech_audio():
    def element(kind, payload):
        return bytes.fromhex(kind) + bytes([128 + len(payload)]) + payload

    def track(kind, code):
        return element('ae', element('83', bytes([kind])) + element('22b59c', code))

    def movie(tracks):
        return element('1a45dfa3', b'') + element('18538067', element('1654ae6b', tracks))

    good = movie(track(1, b'und') + track(2, b'ces'))
    assert Policy.czech_mkv(good)
    assert Policy.czech_mkv(movie(track(2, b'cze')))
    assert not Policy.czech_mkv(movie(track(2, b'eng') + track(17, b'ces')))
    assert not Policy.czech_mkv(good[:-1])
    assert not Policy.czech_mkv(b'\x1a\x45\xdf\xa3\x00')


def test_starvation_requires_new_stops_not_low_fill_alone_or_seek():
    state = Policy('one', 'episode')
    assert not any(state.stalled(t, t, False, 0) for t in range(10))
    assert not state.stalled(10, 9, True, 0)
    assert not state.stalled(11, 9, True, 0)
    assert not state.stalled(12, 100, True, 0)
    assert not any(state.stalled(t, 100, False, 0) for t in range(13, 19))
    assert state.stalled(19, 100, False, 0)
    state.reset()
    assert not any(state.stalled(t, x, False, 0) for t, x in enumerate([20, 20, 20, 21, 22, 22]))
    assert state.stalled(6, 22, False, 0)


class Window(dict):
    def getProperty(self, key):
        return self.get(key, '')

    def setProperty(self, key, value):
        self[key] = value

    def clearProperty(self, key):
        self.pop(key, None)


def runtime(monkeypatch):
    win = Window({'SC.play_item': 'ep', 'sc.helper.port': '42',
                  'SC.helper.proxy_session': json.dumps({'session_id': 'one'})})
    clock = [0]
    xbmc = NS(getCondVisibility=lambda key: False, getInfoLabel=lambda key: '0',
              LOGINFO=1, log=lambda *args: None, Monitor=lambda: NS(abortRequested=lambda: False))
    monkeypatch.setitem(sys.modules, 'xbmcgui', NS(Window=lambda wid: win))
    monkeypatch.setitem(sys.modules, 'xbmc', xbmc)
    monkeypatch.setattr(helper.time, 'monotonic', lambda: clock[0])
    played = []
    player = NS(win=win, _active_playback_context='ep', isPlayingVideo1=lambda: True,
                getPlayingFile=lambda: 'http://127.0.0.1:42/stream/one', getTime=lambda: 426.25,
                getTotalTime=lambda: 1364, current_time=426.25, play=lambda *args: played.append(args))
    return player, win, clock, played


def test_manual_and_wrong_handles_are_never_armed(monkeypatch):
    player, win, _, _ = runtime(monkeypatch)
    Policy.arm(win, player.getPlayingFile(), False)
    helper._signal_edge('one', 'b01')
    assert not win.getProperty('SC.adaptive.edge')
    Policy.arm(win, player.getPlayingFile(), True)
    helper._signal_edge('other', 'b01')
    assert not win.getProperty('SC.adaptive.edge')


def test_only_one_request_after_the_helper_tried_another_server(monkeypatch):
    import threading
    player, win, clock, _ = runtime(monkeypatch)
    starts = []
    monkeypatch.setattr(threading, 'Thread', lambda **kw: NS(start=lambda: starts.append(kw['name'])))
    Policy.arm(win, player.getPlayingFile(), True)
    for clock[0] in range(15):
        Policy.tick(player)
    assert not starts
    helper._signal_edge('one', 'b01')
    for clock[0] in range(15, 25):
        Policy.tick(player)
    assert not starts
    for clock[0] in range(25, 50):
        Policy.tick(player)
    assert len(starts) == 1


@pytest.mark.parametrize('condition', ['stop', 'new', 'seek', 'credits', 'changed', 'valid', 'failure'])
def test_exact_position_and_cancellation_during_resolution(monkeypatch, condition):
    player, win, _, played = runtime(monkeypatch)
    Policy.arm(win, player.getPlayingFile(), True)
    helper._signal_edge('one', 'b01')
    state = Policy('one', 'ep')
    state.edge = win['SC.adaptive.edge']
    state.server = 'b01'
    if condition == 'stop':
        player.isPlayingVideo1 = lambda: False
    if condition == 'new':
        win['SC.play_item'] = 'new-episode'
    if condition == 'seek':
        sys.modules['xbmc'].getCondVisibility = lambda expr: True
    if condition == 'credits':
        player.getTime = lambda: 1340
    if condition == 'changed':
        player.getPlayingFile = lambda: '/some/local/file'
    properties = {}
    item = NS(setProperty=properties.__setitem__,
              getVideoInfoTag=lambda: NS(setResumePoint=lambda *args: properties.update(resume=args)))
    kr = NS(_remember_proxy_session=lambda *args: win.setProperty('SC.helper.proxy_session', 'new'))
    if condition == 'failure':
        player.play = lambda *args: (_ for _ in ()).throw(RuntimeError())
        with pytest.raises(RuntimeError):
            state.handoff(player, item, 'new-url', kr, 'id', 'next', 'selected', 'key')
        assert win['SC.play_item'] == 'ep' and 'one' in win['SC.helper.proxy_session']
        return
    state.handoff(player, item, 'new-url', kr, 'id', 'next', 'selected', 'key')
    if condition == 'valid':
        assert properties == {'StartOffset': '426.250', 'resume': (426.25, 1364)}
        assert played == [('new-url', item)] and win['SC.play_item'] == 'next'
        assert not win.getProperty('SC.adaptive.automatic')
    else:
        assert not played and not properties


@pytest.mark.parametrize('case', ['ok', 'wrong-episode', 'stop', 'track', 'seek', 'account', 'header'])
def test_complete_recovery_including_late_player_changes(monkeypatch, case):
    player, win, _, played = runtime(monkeypatch)

    def check_log(message, level):
        if sys.exc_info()[1] is not None:
            raise sys.exc_info()[1]

    sys.modules['xbmc'].log = check_log
    meta = {'id': '17', 'info': {'mediatype': 'episode', 'season': 3, 'episode': 10}}
    context = json.dumps({'strms': original(), 'info': meta})
    player._active_playback_context = win['SC.play_item'] = context
    Policy.arm(win, player.getPlayingFile(), True)
    helper._signal_edge('one', 'b01')
    state = Policy('one', context)
    state.edge = win['SC.adaptive.edge']
    state.server = 'b01'
    flags = {'system.auth_token': 'fixture'}
    properties = {}

    class Item:
        def __init__(self, data, resolve):
            assert not resolve
            self.item = NS(setProperty=properties.__setitem__, setPath=lambda value: None,
                           getVideoInfoTag=lambda: NS(setResumePoint=lambda *args: None))

        def _select_automatic(self):
            assert self._adaptive_source == original() and self.params == {}
            self.selected = self.streams[0]

    def bind(name, **attributes):
        monkeypatch.setitem(sys.modules, 'resources.lib.' + name, NS(**attributes))

    kr = NS(get_token=lambda: 'fixture', _remember_proxy_session=lambda *args: None)
    bind('api.kraska', getKraInstance=lambda: kr)
    bind('api.sc', Sc=NS(parental_control_is_active=lambda: False))
    bind('common.stream_metadata', apply_local_proxy_metadata=lambda *args: None)
    bind('constants', SC=NS(STREAM_FILTER_PREFS='filters', SELECTED_ITEM='selected'))
    bind('gui.item', SCPlayItem=Item)
    bind('kodiutils', get_setting=flags.get, get_setting_as_bool=lambda key: True)
    state.czech_audio = lambda: case != 'track'

    def catalogue(path, params, account):
        if path.startswith('/Play/'):
            return {'info': dict(meta, id='18') if case == 'wrong-episode' else meta,
                    'strms': [stream(3533442)]}
        return {'version': 2, 'v2': 'fixture'}

    def probe(port, handle):
        assert port == '42' and handle == 'two'
        player.getTime = lambda: 428.5
        if case == 'stop':
            player.isPlayingVideo1 = lambda: False
        if case == 'seek':
            sys.modules['xbmc'].getCondVisibility = lambda expr: True
        if case == 'account':
            flags['system.auth_token'] = 'another'
        return case != 'header'

    state.catalog = catalogue
    state.proxy = lambda *args: 'http://127.0.0.1:42/stream/two'
    state.probe = probe
    state.recover(player)
    if case == 'ok':
        assert len(played) == 1 and properties['StartOffset'] == '428.500'
        assert json.loads(win['SC.play_item'])['strms']['sid'] == 'two'
        assert json.loads(win['selected'])['play_url'] == '/Play/17/3/10'
    else:
        assert not played and win['SC.play_item'] == context
