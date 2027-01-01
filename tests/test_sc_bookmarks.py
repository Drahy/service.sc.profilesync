import copy
from datetime import datetime
import json
import sqlite3
import sys
from types import SimpleNamespace

import pytest

from resources.lib import sc_bookmarks as marks, sc_browse as browse


def uri(ident, path):
    return marks.PLUGIN + '?id=' + ident.encode().hex() + '&url=' + path.encode().hex()


def record(value):
    return {'v': [1550000000000, 0, 'peer'], 'value': value}


def videos(path=':memory:'):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE path (idPath, strPath);
        CREATE TABLE files (idFile, idPath, strFilename, lastPlayed, playCount);
        CREATE TABLE bookmark (idFile, type, timeInSeconds, totalTimeInSeconds);
        INSERT INTO path VALUES (1, 'plugin://plugin.video.stream-cinema/');
    """)
    return db


@pytest.fixture
def profile():
    db = videos()
    db.executemany("INSERT INTO files VALUES (?,1,?,?,NULL)", [
        (1, uri('21', '/Play/m_alias/1/4'), '2020-06-02 12:00:00'),
        (2, uri('52', '/Play/movie-alias'), '2020-06-04 12:00:00'),
    ])
    db.executemany("INSERT INTO bookmark VALUES (?,1,?,?)", [(1, 150.38, 2400), (2, 123.5, 7200.4)])
    movie = {'type': 'video', 'url': '/Play/52', 'id': '52', 'lid': 'lastf',
             'info': {'mediatype': 'movie', 'duration': 7200, 'title': 'Movie'}}
    rows = {'lasts': {'list': ['21']}, 'lastf': {'list': [52]},
            'SCKODIItem-21': {'last_ep': '1x3', 'last_played:1:3': '2020-06-01 11:10:09',
                              'series:1': {'3': True}, 'watched:1:4': 150.3},
            'sc_history_titles_lastf': {'details': {'52': {'item': movie}}}}
    records = {'list|lasts|21': record(True), 'list|lastf|52': record(True),
               'history|21|1|4': record({'position': 150.3}), 'current|21': record('1x3')}
    db.commit()
    yield db, rows, records
    db.close()


def find(profile, hints=None):
    return marks.resolve(*profile, browse.episode_visit, hints)


def test_play_identity_is_strict():
    assert marks.identity(marks.PLUGIN + '?url=/Play/13/0/4') == ('13', '0x4')
    assert marks.identity(marks.PLUGIN + '?url=%2FPlay%2F13') == ('13', '')
    assert marks.identity(uri('14', '/Play/opaque_99/5/7')) == ('14', '5x7')
    for candidate in [uri('13', '/Play/21'), uri('14', '/Play/14/1/0'), uri('14', '/FGet/14'),
                      uri('14', '/Play/other/4/1') + '&id=3134', uri('14', '/Play/14') + '#section',
                      marks.PLUGIN + '?url=/Play/alias', marks.PLUGIN + '?url=/Play/14&action=play',
                      uri('14', 'https://example.org/Play/14'), uri('14', '/Play/14').replace('cinema', 'other'),
                      'plugin://plugin.video.stream-cinema@other/?url=/Play/14']:
        assert marks.identity(candidate) is None


def test_last_seen_and_season_entry_agree_without_changing_shared_history(profile, monkeypatch):
    db, rows, records = profile
    saved = copy.deepcopy((rows, records))
    db.execute('PRAGMA query_only=ON')
    hints = find(profile)
    assert hints['21']['position'] == 150.3
    assert hints['52']['position'] == 123.5
    monkeypatch.setattr(browse, '_bookmarks', lambda records=None: hints)
    monkeypatch.setattr(browse, '_local_records', lambda: records)
    data = rows['SCKODIItem-21']
    details = rows['sc_history_titles_lastf']['details']
    titles = {'lasts': {'21': 'Show'}}
    menu = browse.combined_history_response(
        [('lasts', ['21']), ('lastf', ['52'])], None, lambda n: rows.get('SCKODIItem-' + n, {}),
        'History', 'More', titles=titles, details={'lastf': details}, local_only=True)['menu']
    assert [row['id'] for row in menu] == ['52', '21']
    for movie in [menu[0], browse.history_response(['52'], None, 'lastf', 'Films', 'Next',
                                                   details=details, local_only=True)['menu'][0]]:
        result = browse.last_seen_item(movie, lambda _: pytest.fail())
        assert result['info']['ResumeTime'] == 123.5 and result['info']['TotalTime'] == 7200.4
        assert 'ResumeTime' not in movie['info']
    show = browse.last_seen_item(menu[1], lambda _: browse.most_recent_episode(data))
    assert show['resume_season'] == '1' and show['resume_episode'] == '4'
    assert browse.last_seen_item(dict(menu[1], lid='p-lasts'), lambda _: '1x3')['resume_episode'] == '3'
    assert browse.last_seen_item(menu[1], lambda _: '2x7')['resume_episode'] == '7'
    storage = SimpleNamespace(Storage=lambda _: SimpleNamespace(data=data, load=lambda force: None))
    monkeypatch.setitem(sys.modules, 'resources.lib.common.storage', storage)
    assert browse.current_visit('21') == (datetime(2020, 6, 2, 12).timestamp(), '1x4')
    props = {}
    window = SimpleNamespace(getProperty=props.get, setProperty=props.__setitem__)
    assert browse.request_season_entry('/FGet/21', dict(show, resume_episode='3'), window)
    assert json.loads(props[browse.SEASON_ENTRY_PROPERTY])['episode'] == '4'
    assert not browse.request_season_entry('/FGet/21', show, window)
    assert saved == (rows, records)


@pytest.mark.parametrize('change', [
    {'last_played:1:3': '2020-06-03 12:00:00'}, {'last_played:1:4': '2019-01-03 00:00:00'},
    {'watched:1:4': 220}, {'watched:1:4': 0}, {'play_count:1:4': 1}, {'series:1': {'4': True}},
])
def test_keep_newer_episode_and_never_resurrect_completed_or_cleared_data(profile, change):
    profile[1]['SCKODIItem-21'].update(change)
    assert set(find(profile)) == {'52'}


@pytest.mark.parametrize('key,value', [
    ('list|lasts|21', None), ('history|21|1|4', None), ('history|21|1|-', 12345),
    ('current|21', None), ('history|21|1|4', {'position': 150.3, 'watched': True}),
])
def test_shared_deletions_resets_and_completions_win(profile, key, value):
    profile[2][key] = record(value)
    assert set(find(profile)) == {'52'}


def test_local_clear_removal_and_watched_list_win(profile):
    _, rows, records = profile
    rows['season_history_resets'] = {'history|21|1|-': 5}
    records['history|52|-|-'] = record(None)
    assert not find(profile)
    del rows['season_history_resets'], records['history|52|-|-']
    rows['all_watched'] = {'list': ['21/1/4', '52']}
    assert not find(profile)
    del rows['all_watched'], rows['lastf'], rows['lasts']
    rows['p-lasts'] = {'list': ['21']}
    assert not find(profile)


@pytest.mark.parametrize('query', [
    'UPDATE bookmark SET type=0', 'UPDATE bookmark SET timeInSeconds=9.9',
    'UPDATE bookmark SET timeInSeconds=totalTimeInSeconds * 0.8', 'UPDATE files SET playCount=1',
    'UPDATE files SET lastPlayed=NULL', "UPDATE files SET lastPlayed='2100-01-01 10:00:00'",
    "UPDATE files SET lastPlayed='unknown'", 'UPDATE bookmark SET totalTimeInSeconds=0',
])
def test_reject_incomplete_and_unreliable_bookmarks(profile, query):
    profile[0].execute(query)
    assert not find(profile)


def test_same_title_different_cut_existing_sc_progress_or_newer_stop(profile):
    db, rows, records = profile
    movie = rows['sc_history_titles_lastf']['details']['52']['item']
    movie['info']['duration'] = 7300
    assert '52' not in find(profile)
    movie['info']['duration'] = 7200
    rows['SCKODIItem-52'] = {'watched': 45}
    assert '52' not in find(profile)
    del rows['SCKODIItem-52']
    db.execute("INSERT INTO files VALUES (3,1,'?url=/Play/52','2020-06-05 10:00:00',NULL)")
    assert '52' not in find(profile)


def test_only_current_verified_peer_hints_can_fill_gaps(profile):
    db, rows, records = profile
    original = find(profile)
    db.execute("DELETE FROM files WHERE idFile=2")
    db.execute("UPDATE bookmark SET timeInSeconds=300 WHERE idFile=1")
    assert not find(profile)
    assert find(profile, original) == original
    db.execute("UPDATE bookmark SET timeInSeconds=150.3 WHERE idFile=1")
    db.execute("UPDATE files SET lastPlayed='2020-06-05 10:00:00' WHERE idFile=1")
    assert find(profile, original)['21']['played'] > original['21']['played']
    db.execute("DELETE FROM files")
    records['history|21|1|4']['v'][1] += 1
    records['list|lastf|52']['v'][1] += 1
    assert not find(profile, original)
    assert not find(profile, {'21': {'episode': '1x4'}, '52': 'bad'})


def test_active_profile_reads_newest_database_once_and_degrades_without_it(profile, tmp_path, monkeypatch):
    db, rows, records = profile
    sc = tmp_path / 'addon_data/plugin.video.stream-cinema'
    sc.mkdir(parents=True)
    with sqlite3.connect(sc / 'storage.db') as storage:
        storage.execute("CREATE TABLE storage (item_key, item_value)")
        storage.executemany("INSERT INTO storage VALUES (?, ?)", [(k, json.dumps(v)) for k, v in rows.items()])
    storage.close()
    with sqlite3.connect(tmp_path / 'MyVideos105.db') as target:
        db.backup(target)
    target.close()
    (tmp_path / 'MyVideos99.db').write_bytes(b'old')
    (tmp_path / 'MyVideos-invalid.db').write_bytes(b'invalid')
    state = tmp_path / 'addon_data/service.sc.profilesync'
    state.mkdir()
    (state / 'bookmark-evidence.json').write_bytes(b'corrupt')
    monkeypatch.setitem(sys.modules, 'xbmcvfs', SimpleNamespace(translatePath=lambda _: str(tmp_path)))
    gui = SimpleNamespace(get_history_item_name=lambda category: category)
    monkeypatch.setitem(sys.modules, 'resources.lib.gui.item', gui)
    monkeypatch.setattr(browse, '_bookmark_cache', None)
    ready = browse._bookmarks(records)
    assert ready == find(profile)
    assert browse._bookmarks() is ready
    gui.get_history_item_name = lambda category: 'p-' + category
    assert browse._bookmarks() == {}
    (tmp_path / 'MyVideos105.db').write_bytes(b'invalid')
    assert marks.read_local(tmp_path, sc, state, records, browse.episode_visit) == {}
    assert marks.read_local(tmp_path, tmp_path / 'missing', state, records, browse.episode_visit) == {}
    assert not (tmp_path / 'missing').exists()
