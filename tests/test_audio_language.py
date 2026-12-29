"""Startup audio selection without Kodi or a network connection."""

import unittest
from unittest.mock import Mock

from integration.sc_audio_language import apply_audio_policy, choose_audio


TRACKS = [
    {'index': 0, 'language': '', 'name': '', 'codec': 'dts', 'isdefault': True},
    {'index': 1, 'language': 'cs', 'name': 'Cz', 'codec': 'ac3'},
]


def choose(tracks=TRACKS, active=0, prefs=(None, 'CZ', 'EN'), catalogue=('cz', 'cz')):
    return choose_audio(tracks, {'index': active}, prefs, catalogue)


class AudioSelection(unittest.TestCase):
    def test_file_tag_beats_duplicate_catalogue_and_default(self):
        self.assertEqual(choose(), 1)
        self.assertIsNone(choose(active=1))
        for tag in ('cs', 'cs-CZ', 'CZ', 'cze', 'ces', 'Czech', 'čeština'):
            with self.subTest(tag=tag):
                self.assertEqual(choose([TRACKS[0], {'index': 1, 'language': tag}]), 1)

    def test_exact_name_beats_catalogue_but_never_a_language_tag(self):
        named = {'index': 1, 'language': 'und', 'name': 'Cz'}
        self.assertEqual(choose([TRACKS[0], named]), 1)
        self.assertEqual(choose([dict(named, index=0), TRACKS[1]]), 1)
        self.assertIsNone(choose([TRACKS[0], dict(named, name='Cz commentary')]))
        self.assertIsNone(choose([TRACKS[0], dict(named, language='eng')]))

    def test_title_and_profile_preferences_before_general_fallback(self):
        tracks = [{'index': 0, 'language': 'eng'}, TRACKS[1], {'index': 2, 'language': 'slk'}]
        self.assertEqual(choose(tracks, 1, ('EN', 'CZ', 'SK')), 0)
        self.assertEqual(choose(tracks, 1, (None, 'SK', 'CZ')), 2)
        self.assertEqual(choose(tracks, 0, ('DE', 'CZ', 'EN')), 1)
        self.assertEqual(choose(tracks, 2, (None, 'HU', 'EN')), 0)
        self.assertIsNone(choose(tracks, 0, ('EN', 'CZ', 'SK')))

    def test_current_track_wins_same_language_tie(self):
        self.assertIsNone(choose([{'index': 0, 'language': 'ces'}, TRACKS[1]], 1))
        self.assertIsNone(choose([TRACKS[0], {'index': 1}], 1))

    def test_catalogue_only_fills_unidentified_aligned_tracks(self):
        unknown = [{'index': 1, 'language': 'und'}, TRACKS[0]]
        self.assertEqual(choose(unknown, catalogue=['en', 'cz']), 1)
        self.assertIsNone(choose(unknown, catalogue=['en', 'cz', 'de']))
        self.assertIsNone(choose(unknown, catalogue=None))
        self.assertIsNone(choose([{'index': 0, 'language': 'eng'},
                                  {'index': 1, 'language': 'fra'}]))

    def test_only_real_stream_indices_can_be_selected(self):
        self.assertEqual(choose([dict(TRACKS[1], index=5), TRACKS[0]]), 5)
        self.assertIsNone(choose([TRACKS[0], {'index': 5}], catalogue=['en', 'cz']))
        for tracks in ([], [TRACKS[0]], [TRACKS[0], TRACKS[0]], [TRACKS[0], {}]):
            self.assertIsNone(choose(tracks))
        self.assertIsNone(choose(active=6))


class Startup(unittest.TestCase):
    def setUp(self):
        self.player = Mock()
        self.player.isPlayback.return_value = True
        self.player.win.getProperty.return_value = 'episode'
        self.monitor = Mock()
        self.monitor.abortRequested.return_value = False
        self.monitor.waitForAbort.return_value = False
        self.active = {'result': [{'playerid': 0, 'type': 'audio'}, {'playerid': 7, 'type': 'video'}]}
        self.ready = {'result': {'audiostreams': TRACKS, 'currentaudiostream': TRACKS[0]}}

    def start(self, *answers):
        self.rpc = Mock(side_effect=answers)
        return apply_audio_policy(self.player, 'episode', (None, 'CZ', 'EN'),
                                  ['cz', 'cz'], self.rpc, self.monitor)

    def test_startup_reads_video_and_changes_audio_once(self):
        self.assertEqual(self.start(self.active, self.ready), 1)
        self.rpc.assert_called_with(method='Player.GetProperties', params={
            'playerid': 7, 'properties': ['audiostreams', 'currentaudiostream']})
        self.player.setAudioStream.assert_called_once_with(1)
        self.monitor.waitForAbort.assert_not_called()
        self.player.showSubtitles.assert_not_called()

    def test_delayed_tracks_and_manual_change_during_startup(self):
        early = {'result': {'audiostreams': TRACKS[:1], 'currentaudiostream': TRACKS[0]}}
        self.assertEqual(self.start(self.active, early, self.ready), 1)
        self.monitor.waitForAbort.assert_called_once_with(0.1)
        other = {'result': {'audiostreams': [], 'currentaudiostream': {'index': 2}}}
        self.assertIsNone(self.start(self.active, other, self.ready))
        self.player.setAudioStream.assert_called_once_with(1)

    def test_no_audio_change_for_stale_context_abort_or_stopped_video(self):
        self.assertIsNone(self.start({'result': []}))
        self.player.win.getProperty.side_effect = ['episode', 'next']
        self.assertIsNone(self.start(self.active, self.ready))
        self.player.win.getProperty.side_effect = None
        self.monitor.waitForAbort.return_value = True
        self.assertIsNone(self.start(self.active, {'result': {}}))
        self.player.isPlayback.return_value = False
        self.assertIsNone(self.start())
        self.player.setAudioStream.assert_not_called()

    def test_legacy_stream_names_when_json_rpc_is_unavailable(self):
        self.player.getAvailableAudioStreams.return_value = ['English', 'Czech']
        self.assertEqual(self.start(self.active, {'error': {}}), 1)
        self.player.setAudioStream.assert_called_once_with(1)
