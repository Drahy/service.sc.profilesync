import json
import sqlite3
import zipfile

from resources.lib.sc_browse import (LocalArtCache, combined_history_response, history_response,
                                     remember_playback_metadata, recover_cached_metadata)
from integration.seed_local_history import apply_seed


def no_network(_):
    raise AssertionError('Last Seen attempted a catalogue request')


def test_single_and_combined_history_never_fetch_uncached_entries():
    titles = {'lasts': {'42': 'Example show'}, 'lastf': {'7': 'Example movie'}}
    lists = [('lasts', ['42', '43']), ('lastf', ['7'])]
    combined = combined_history_response(lists, no_network, lambda _: {}, 'History', 'Next',
                                        titles=titles, local_only=True)
    assert {item['id'] for item in combined['menu']} == {'42', '7'}
    assert lists[0][1] == ['42', '43']
    single = history_response(['42', '43'], no_network, 'lasts', 'History', 'Next',
                              titles=titles['lasts'], local_only=True)
    assert [item['id'] for item in single['menu']] == ['42']


def test_home_shows_every_named_entry_and_orders_partial_movies_by_progress(monkeypatch):
    shows = [str(n) for n in range(1, 25)]
    lists = [('lasts', shows), ('lastf', ['91', '92', '93', '92']), ('lastd', ['94']), ('lastk', ['95'])]
    titles = {'lasts': {n: 'Series ' + n for n in shows}, 'lastf': {'92': 'Film', '93': 'Older'},
              'lastd': {'94': 'Documentary'}, 'lastk': {'95': 'Kids'}}
    records = {'list|lastf|92': {'value': True, 'v': [1740000000000, 0, 'abc']},
               'history|92|-|-': {'value': {'position': 85.5}, 'v': [1790000000000, 1, 'abc']},
               'list|lastd|94': {'value': True, 'v': [1780000000000, 1, 'abc']},
               'list|lastk|95': {'value': None, 'v': [1810000000000, 1, 'abc']},
               'list|lastf|93': {'value': True, 'v': [0, 0, 'abc']},
               'history|93|-|-': {'value': {'position': 100}, 'v': [1820000000000, 2, 'abc']}}
    monkeypatch.setattr('resources.lib.sc_browse._local_records', lambda: records)

    def read(ident):
        if ident in shows:
            return {'last_played:1:3': '2025-11-06T15:00:00Z'}
        return {'watched': 85.5}

    args = (lists, no_network, read, 'Last Seen', 'Next')
    options = dict(titles=titles, local_only=True, webshare={'abc': {'played': 1785000000000}})
    rows = combined_history_response(*args, **options)['menu']
    assert len(rows) == 29
    assert rows[0]['url'] == '/Play/92' and rows[0]['lid'] == 'lastf'
    assert rows[1]['type'] == 'webshare-history'
    assert rows[2]['lid'] == 'lastd'
    assert [row['id'] for row in rows[3:27]] == shows
    assert {row['id'] for row in rows[-2:]} == {'93', '95'}
    first = combined_history_response(*args, size=27, **options)['menu']
    assert first[:-1] == rows[:27] and first[-1]['id'] == 'last-all'
    assert combined_history_response(*args, size=27, page=1, **options)['menu'] == rows[27:]
    assert history_response(shows, no_network, 'lasts', 'Shows', 'Next', local_only=True,
                            titles=titles['lasts'])['menu'][-1]['id'] == 'lasts'


def test_cached_titles_do_not_take_page_slots_or_leak_between_profiles(monkeypatch):
    monkeypatch.setattr('resources.lib.sc_browse._local_records', lambda: {
        'list|lastf|4': {'value': True, 'v': [1800000000000, 0, 'abc']},
        'list|p-lastf|4': {'value': True, 'v': ['broken']}})
    opts = dict(local_only=True, titles={'lastf': {'2': 'Hidden'}, 'p-lastf': {'3': 'Movie', '4': 'Next'}},
                details={'p-lastf': {'3': {'visited': 100}, '4': {'at': 200}}}, size=1)
    args = ([('p-lastf', ['2', '4', '3'])], no_network, lambda _: {}, 'Last Seen', 'Next')
    first = combined_history_response(*args, **opts)['menu']
    assert first[0]['id'] == '3' and first[0]['lid'] == 'p-lastf'
    assert [r['id'] for r in combined_history_response(*args, page=1, **opts)['menu']] == ['4']


def test_movie_metadata_keeps_duration_and_refreshes_when_played_again(monkeypatch):
    stores = {}
    source = {'id': '5', 'info': {'duration': '5400'}, 'i18n_info': {'cs': {'title': 'Film'}},
              'strms': ['private']}
    monkeypatch.setattr('resources.lib.sc_browse.time.time', lambda: 10)
    remember_playback_metadata(source, ('lastf', '5'), lambda key: stores.setdefault(key, {}))
    saved = stores['sc_history_titles_lastf']['details']['5']
    assert saved['item']['info'] == {'title': 'Film', 'mediatype': 'movie', 'duration': 5400}
    assert 'strms' not in saved['item']
    source['info']['duration'] = None
    monkeypatch.setattr('resources.lib.sc_browse.time.time', lambda: 20)
    remember_playback_metadata(source, ('lastf', '5'), stores.get)
    updated = stores['sc_history_titles_lastf']['details']['5']
    assert updated['visited'] == 20 and updated['at'] == 10
    assert updated['item'] == saved['item']


def test_cached_movie_duration_repairs_a_title_only_entry(tmp_path):
    cache = tmp_path / 'simplecache.db'
    with sqlite3.connect(cache) as connection:
        connection.execute('create table simplecache (data text)')
        connection.execute('insert into simplecache values (?)', (json.dumps({'menu': [
            {'id': '5', 'info': {'mediatype': 'episode', 'duration': 10}},
            {'id': '5', 'info': {'mediatype': 'movie', 'duration': '5600', 'title': 'Alternate'}}]}),))
    connection.close()
    details = {'lastf': {'5': {'item': {'info': {'title': 'Original'}}}}}
    recover_cached_metadata(str(cache), [('lastf', ['5'])], {}, details)
    assert details['lastf']['5']['item']['info'] == {'title': 'Original', 'duration': 5600}


def test_local_history_never_passes_uncached_remote_art_or_cast_to_kodi(tmp_path):
    images = tmp_path / 'Thumbnails'
    images.mkdir()
    (images / 'poster.jpg').write_bytes(b'image')
    database = tmp_path / 'Textures13.db'
    c = sqlite3.connect(database)
    c.execute('create table texture (url text, cachedurl text)')
    c.execute('insert into texture values (?,?)', ('https://catalog.test/poster', 'poster.jpg'))
    c.execute('insert into texture values (?,?)', ('https://catalog.test/unsafe', '../outside.jpg'))
    c.commit()
    c.close()
    item = {'type': 'dir', 'id': '42', 'url': '/FGet/42', 'info': {'title': 'Show'},
            'art': {'poster': 'https://catalog.test/poster', 'fanart': 'https://catalog.test/missing',
                    'bad': 'https://catalog.test/unsafe',
                    'uppercase': 'HTTPS://catalog.test/missing',
                    'network_path': '//catalog.test/missing'},
            'i18n_art': {'cs': {'thumb': 'image://https%3a%2f%2fcatalog.test%2fposter/'}},
            'cast': [{'thumbnail': 'https://catalog.test/actor'}]}
    cache = {'42': {'item': item}}
    resolver = LocalArtCache(str(database), str(images))
    result = history_response(['42'], no_network, 'lasts', 'History', 'Next', details=cache,
                              local_only=True, local_art=resolver)
    resolver.close()
    shown = result['menu'][0]
    assert shown['art'] == {'poster': str(images / 'poster.jpg')}
    assert shown['i18n_art']['cs']['thumb'] == str(images / 'poster.jpg')
    assert 'cast' not in shown
    assert cache['42']['item'] == item


def test_locally_cached_art_is_retained_after_kodi_clears_its_thumbnails(tmp_path):
    images = tmp_path / 'Thumbnails'
    images.mkdir()
    poster = images / 'poster.jpg'
    poster.write_bytes(b'image')
    database = tmp_path / 'Textures13.db'
    connection = sqlite3.connect(database)
    connection.execute('create table texture (url text, cachedurl text)')
    connection.execute('insert into texture values (?,?)', ('https://catalog.test/poster', 'poster.jpg'))
    connection.commit()
    connection.close()
    archive = tmp_path / 'history-art'
    resolver = LocalArtCache(str(database), str(images), str(archive))
    retained = resolver('https://catalog.test/poster')
    resolver.close()
    poster.unlink()
    resolver = LocalArtCache(str(database), str(images), str(archive))
    assert resolver('https://catalog.test/poster') == retained
    assert (archive / __import__('pathlib').Path(retained).name).read_bytes() == b'image'
    resolver.close()


def test_recover_history_from_local_catalogue_without_renaming_episodes_as_shows(tmp_path):
    path = tmp_path / 'simplecache.db'
    c = sqlite3.connect(path)
    c.execute('create table simplecache (data text)')
    c.execute('insert into simplecache values (?)', (json.dumps({'menu': [
        {'id': '42', 'type': 'video', 'info': {'mediatype': 'episode', 'tvshowtitle': 'Series',
                                                   'title': 'Episode', 'season': 2, 'episode': 4},
         'i18n_art': {'cs': {'poster': 'https://catalog.test/art'}}},
        {'id': '7', 'type': 'video', 'info': {'mediatype': 'movie'},
         'i18n_info': {'cs': {'title': 'Movie'}}},
        {'id': '99', 'type': 'video', 'info': {'mediatype': 'movie', 'title': 'Unrelated'}}
    ]}),))
    c.commit()
    c.close()
    titles, details = {}, {}
    recover_cached_metadata(str(path), [('lasts', ['42']), ('lastf', ['7'])], titles, details)
    assert titles == {'lasts': {'42': 'Series'}, 'lastf': {'7': 'Movie'}}
    assert details['lasts']['42']['item']['url'] == '/FGet/42'
    assert 'season' not in details['lasts']['42']['item']['info']
    assert details['lastf']['7']['item']['url'] == '/Play/7'


def test_confirmed_playback_saves_presentation_not_streams():
    class Store(dict):
        pass
    stores = {}
    factory = lambda name: stores.setdefault(name, Store())
    item = {'id': '42', 'info': {'tvshowtitle': 'Series', 'episode': 3},
            'art': {'poster': 'https://catalog.test/poster'}, 'strms': [{'url': 'secret'}]}
    remember_playback_metadata(item, ('lasts', '42'), factory)
    saved = stores['sc_history_titles_lasts']
    assert saved['titles']['42'] == 'Series'
    assert 'strms' not in saved['details']['42']['item']
    remember_playback_metadata(item, ('lasts', '43'), factory)
    assert '43' not in saved['titles']


def test_seed_only_enriches_current_history_and_keeps_existing_details(tmp_path):
    database = tmp_path / 'storage.db'
    connection = sqlite3.connect(database)
    connection.execute('create table storage (item_key text primary key, item_value text)')
    original_list = {'list': ['42']}
    existing = {'titles': {'42': 'Existing title'}, 'details': {}}
    connection.executemany('insert into storage values (?,?)', [
        ('lasts', json.dumps(original_list)), ('sc_history_titles_lasts', json.dumps(existing)),
        ('SCKODIItem-42', json.dumps({'last_ep': '2x3'}))])
    connection.commit()
    connection.close()
    archive = tmp_path / 'seed.zip'
    with zipfile.ZipFile(archive, 'w') as bundle:
        bundle.writestr('history.json', json.dumps({'categories': {'lasts': {
            'titles': {'42': 'Other title', '43': 'Deleted'},
            'details': {'42': {'item': {'id': '42'}}, '43': {'item': {'id': '43'}}}}}}))
        bundle.writestr('art/' + 'a' * 64 + '.jpg', b'image')
        bundle.writestr('art/../../outside.jpg', b'not extracted')
    assert apply_seed(str(database), str(tmp_path), str(archive)) == ['sc_history_titles_lasts']
    connection = sqlite3.connect(database)
    rows = {k: json.loads(v) for k, v in connection.execute('select item_key,item_value from storage')}
    connection.close()
    assert rows['lasts'] == original_list
    assert rows['SCKODIItem-42'] == {'last_ep': '2x3'}
    assert rows['sc_history_titles_lasts']['titles'] == {'42': 'Existing title'}
    assert set(rows['sc_history_titles_lasts']['details']) == {'42'}
    assert (tmp_path / 'last_seen_art' / ('a' * 64 + '.jpg')).read_bytes() == b'image'
    assert not (tmp_path.parent / 'outside.jpg').exists()
