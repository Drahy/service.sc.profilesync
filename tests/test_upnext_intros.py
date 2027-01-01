"""Exercise the same SC provider hook with and without a next episode."""

import sys
from types import SimpleNamespace

import pytest

from integration.patch_upnext_intros import transform_player


SOURCE = """class Player:
    def reset(self, json_data):
        self._active_playback_context = json_data
        self.skip_start = False
        self.skipped_item = None
        self.my_id = 123

    def send(self):
        if self.my_id:
            upnext_data = {'notification_offset': 1800}
            upnext_signal(ADDON_ID, upnext_data)
            self._next_plan = (self._active_playback_context, '/Play/123/1/2', 1800)

    def check(self):
        if get_setting_as_bool('plugin.show.skip.button') and self.isSkipTime():
            if self.skipped_item == self.my_id and self.skip_start is False:
                self.skipStart()
            else:
                self.button = True

    def isSkipTime(self):
        return True

    def skipStart(self):
        self.skip_start = True
        self.seeks.append(self.skip_time_end)
"""


@pytest.fixture
def player(monkeypatch):
    flags = {'enableSkipSegments': True, 'autoSkipIntro': True, 'bingeMode': True}
    addon = SimpleNamespace(getSettingBool=lambda key: flags.get(key, False))
    monkeypatch.setitem(sys.modules, 'xbmcaddon', SimpleNamespace(Addon=lambda name: addon))
    signals = []
    globals_ = dict(ADDON_ID='plugin.video.stream-cinema', get_setting_as_bool=lambda _: True,
                    get_cond_visibility=lambda _: True, upnext_signal=lambda sender, data: signals.append(data))
    text = transform_player(SOURCE)
    assert transform_player(text) == text
    exec(text, globals_)
    p = globals_['Player']()
    p.reset('episode')
    p.flags, p.signals, p.seeks = flags, signals, []
    p.button = False
    p.item = {'info': {'season': 1, 'episode': 1}}
    p.skip_time_start, p.skip_time_end = 0, 52.3
    p.getTotalTime = lambda: 1900
    return p


def test_first_intro_sent_once_with_credit_timing_and_preload_intact(player):
    player.send()
    assert player.signals == [{'notification_offset': 1800,
                               'skip_segments': [{'kind': 'intro', 'start': 0, 'end': 52.3}]}]
    assert player._next_plan == ('episode', '/Play/123/1/2', 1800)
    player.check()
    assert not player.button and not player.seeks
    player.reset('finale')
    player.skip_time_start = 139
    player.skip_time_end = 181
    player.check()
    player.check()
    assert player.seeks == [181] and not player.button


@pytest.mark.parametrize('start,end', [
    (False, 50), (0, False), (None, 55), (-1, 15), (10, 10), (99, 60), (0, 1900),
    (0, 1901), (0, float('inf')), (float('nan'), 55), ('0', 55),
])
def test_bad_or_missing_boundaries_do_not_create_a_seek(player, start, end):
    player.skip_time_start, player.skip_time_end = start, end
    player.send()
    player.check()
    assert player.signals == [{'notification_offset': 1800}]
    assert not player.seeks


def test_delayed_duration_and_episodes_without_a_successor(player):
    player.getTotalTime = lambda: 0
    player.send()
    assert 'skip_segments' not in player.signals[0]
    player.getTotalTime = lambda: 1900
    player.check()
    assert player.seeks == [52.3]


def test_manual_preference_and_movies_do_not_force_an_intro(player):
    player.flags.update(bingeMode=False, autoSkipIntro=False)
    player.send()
    player.check()
    assert player.button and not player.seeks
    player.flags.update(autoSkipIntro=True, playFirstIntro=True)
    assert player._auto_intro() is None
    player.item['info']['episode'] = 2
    assert player._auto_intro()['start'] == 0
    player.item = {'info': {'mediatype': 'movie'}}
    assert player._auto_intro() is None


def test_decline_incompatible_player():
    with pytest.raises(ValueError):
        transform_player(SOURCE.replace('upnext_signal', 'other'))
    with pytest.raises(ValueError):
        transform_player(transform_player(SOURCE).replace('self._intro_handled = False', 'pass'))
