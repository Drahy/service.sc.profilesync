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
