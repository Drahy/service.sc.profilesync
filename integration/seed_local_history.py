"""Merge offline Last Seen presentation data without changing history membership."""

import copy
import json
import os
import re
import sqlite3
import tempfile
import zipfile

ART_NAME = re.compile(r'^art/([0-9a-f]{64}\.(?:jpg|png|webp))$')
NAMESPACES = {'lastf', 'lasts', 'lastd', 'lastk', 'p-lastf', 'p-lasts', 'p-lastd', 'p-lastk'}


def apply_seed(database, profile, archive):
    """Only fill missing metadata for items still in the current local lists."""
    with zipfile.ZipFile(archive) as bundle:
        infos = bundle.infolist()
        if len(infos) > 2000 or any(item.file_size > 2 * 1024 * 1024 for item in infos):
            raise ValueError('History seed is too large')
        payload = json.loads(bundle.read('history.json'))
        if not isinstance(payload, dict) or not isinstance(payload.get('categories'), dict):
            raise ValueError('Invalid history seed')
        art_dir = os.path.join(profile, 'last_seen_art')
        os.makedirs(art_dir, exist_ok=True)
        for info in infos:
            match = ART_NAME.fullmatch(info.filename)
            if not match:
                continue
            destination = os.path.join(art_dir, match.group(1))
            if os.path.exists(destination):
                continue
            temp = tempfile.NamedTemporaryFile(dir=art_dir, prefix='.art-', delete=False)
            try:
                temp.write(bundle.read(info))
                temp.close()
                os.replace(temp.name, destination)
            finally:
                temp.close()
                if os.path.exists(temp.name):
                    os.unlink(temp.name)

    connection = sqlite3.connect(database, timeout=5)
    changed = []
    try:
        connection.execute('BEGIN IMMEDIATE')
        for category, seed in payload['categories'].items():
            if category not in NAMESPACES or not isinstance(seed, dict):
                continue
            row = connection.execute('SELECT item_value FROM storage WHERE item_key=?', (category,)).fetchone()
            try:
                current = json.loads(row[0]) if row else {}
                members = {str(value) for value in current.get('list', []) if str(value).isdigit()}
            except (TypeError, ValueError, AttributeError):
                continue
            namespace = 'sc_history_titles_' + category
            row = connection.execute('SELECT item_value FROM storage WHERE item_key=?', (namespace,)).fetchone()
            try:
                old = json.loads(row[0]) if row else {}
            except (TypeError, ValueError):
                old = {}
            if not isinstance(old, dict):
                old = {}
            updated = copy.deepcopy(old)
            for field in ('titles', 'details'):
                if not isinstance(updated.get(field), dict):
                    updated[field] = {}
                values = seed.get(field, {})
                if not isinstance(values, dict):
                    continue
                for ident, value in values.items():
                    if ident not in members or ident in updated[field]:
                        continue
                    if field == 'titles' and (not isinstance(value, str) or not value.strip() or len(value) > 512):
                        continue
                    if field == 'details' and (not isinstance(value, dict) or not isinstance(value.get('item'), dict)
                                               or str(value['item'].get('id', '')) != ident):
                        continue
                    updated[field][ident] = copy.deepcopy(value)
            if updated != old:
                connection.execute('INSERT OR REPLACE INTO storage(item_key,item_value) VALUES (?,?)',
                                   (namespace, json.dumps(updated, ensure_ascii=False)))
                changed.append(namespace)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
    return changed
