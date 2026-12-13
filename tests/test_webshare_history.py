from contextlib import closing
import sqlite3

import pytest

from resources.lib.webshare_history import bookmark, combined, native, valid_entry

URL = 'plugin://plugin.video.sc.websharebridge/?action=play&ident=abc&name=Title.mkv&size=1000'


def test_latest_native_resume_and_completion_use_durable_id(tmp_path):
    with closing(sqlite3.connect(tmp_path / 'MyVideos150.db')) as db:
        db.executescript("""
            CREATE TABLE files(idFile INTEGER, strFilename TEXT, lastPlayed TEXT, playCount INTEGER);
            CREATE TABLE bookmark(idFile INTEGER, timeInSeconds REAL, totalTimeInSeconds REAL, type INTEGER);
            INSERT INTO bookmark VALUES(1, 697.43, 8700.64, 1), (2, 60, 200, 1), (3, 5, 800, 0);
        """)
        db.executemany("INSERT INTO files VALUES(?,?,?,?)", [
            (1, URL, '2026-01-03 15:05:04', None),
            (2, URL + '&sc_id=1', '2026-01-05 15:05:04', None),
            (3, URL.replace('abc', 'skip'), '2026-01-05 15:05:04', None),
            (4, URL.replace('abc', 'done'), '2026-01-05 15:05:04', 1),
            (5, URL + '&continue=1', '2026-01-01 15:05:04', 1)])
        db.commit()
    entries = native(tmp_path)
    assert set(entries) == {'abc', 'done'}
    assert entries['done']['finished'] and entries['abc']['position'] == 697.43
    assert valid_entry('abc', entries['abc'])
    later = dict(entries['abc'], played=entries['abc']['played'] + 100, position=120)
    assert combined(entries, {'webshare|abc': {'value': later}})['abc'] == later
    assert native(tmp_path / 'missing') == {}


@pytest.mark.parametrize('bad', [
    URL + '&token=private', URL + '&show=Bad', URL.replace('Title', 'https%3A%2F%2Fexample'),
    URL.replace('abc', 'bad%2Ffile'), URL.replace('bridge', 'bridge.invalid'), URL.replace('play', 'browse')
])
def test_local_secrets_aliases_and_matched_links_are_excluded(bad):
    assert bookmark(bad, '2026-01-02 12:00:00', None, 100, 500) is None


def test_rejects_malformed_and_extra_fields():
    entry = bookmark(URL, '2026-01-02 12:00:00', None, 100, 500)
    for field in [{'password': 'private'}, {'duration': -1}, {'id': 'other'}, {'position': float('nan')},
                  {'name': 'token=secret.mkv'}, {'name': 'https://other.mkv'}, {'finished': True}]:
        assert not valid_entry('abc', dict(entry, **field))
