"""Retirer les fiches dont la publication est durablement introuvable."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import re
import tempfile
import time
from urllib.request import urlopen

from catalogue import Catalogue
from database import Postgres
from telegram_api import Telegram

BATCH_SIZE = 24
MIN_INTERVAL = 240
CONFIRMATIONS = 3


def publication_status(username, message_id):
    url = f'https://t.me/{username}/{message_id}?embed=1&mode=tme'
    try:
        with urlopen(url, timeout=5) as response:
            if response.status != 200 or response.geturl() != url:
                return None
            body = response.read(500_001)
    except OSError:
        return None
    if len(body) > 500_000:
        return None
    expected = f'data-post="{username}/{message_id}"'.lower().encode()
    if expected in body.lower():
        return 'present'
    if re.search(rb'class="tgme_widget_message_error"[^>]*>\s*Post not found\s*<', body):
        return 'missing'
    return None


def purge_missing(store, channel_id, film_id, message_id):
    with store.db:
        # Vérifier la référence à nouveau après les appels réseau.
        if isinstance(store.db, Postgres):
            store.db.execute('LOCK TABLE films, channel_films IN SHARE ROW EXCLUSIVE MODE')
        links = store.db.execute('SELECT channel_id,message_id FROM channel_films WHERE film_id=?',
                                 (film_id,)).fetchall()
        owners = store.db.execute('SELECT film_id FROM channel_films WHERE channel_id=? AND message_id=?',
                                  (channel_id, message_id)).fetchall()
        if links != [(channel_id, message_id)] or owners != [(film_id,)]:
            return False
        store.purge_film(film_id)
        return True


def reconcile(store, channel_id, username, state, now, probe=publication_status):
    channel = [channel_id, username]
    if state.get('channel') != channel:
        state = {}
    rows = store.db.execute('''SELECT c.film_id,c.message_id FROM channel_films c
        JOIN films f ON f.id=c.film_id WHERE c.channel_id=? ORDER BY c.message_id,c.film_id''',
        (channel_id,)).fetchall()
    cursor = tuple(state.get('cursor', (0, 0)))
    ordered = [row for row in rows if (row[1], row[0]) > cursor]
    scan = (ordered or rows)[:BATCH_SIZE]
    pending = state.get('pending', {})
    active = {f'{fid}/{mid}' for fid, mid in rows}
    pending = {key: value for key, value in pending.items() if key in active}
    due = [row for row in rows
           if (entry := pending.get(f'{row[0]}/{row[1]}')) and now - entry[1] >= MIN_INTERVAL]
    batch = list(dict.fromkeys(scan + due[:6]))
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda row: probe(username, row[1]), batch))
    # Un aperçu valide du même canal sert de témoin à chaque passage.
    healthy = 'present' in results
    removed = []
    for (film_id, message_id), status in zip(batch, results):
        key = f'{film_id}/{message_id}'
        if status != 'missing' or not healthy:
            pending.pop(key, None)
            continue
        count, last = pending.get(key, (0, 0))
        if now - last < MIN_INTERVAL:
            continue
        if count + 1 < CONFIRMATIONS:
            pending[key] = [count + 1, now]
        else:
            if purge_missing(store, channel_id, film_id, message_id):
                removed.append((film_id, message_id))
            pending.pop(key, None)
    if scan:
        film_id, message_id = scan[-1]
        cursor = (message_id, film_id)
    return {'channel': channel, 'cursor': cursor, 'pending': pending}, len(batch), removed


def main():
    directory = Path(os.environ['STATE_DIRECTORY'])
    path = directory / 'scan.json'
    state = json.loads(path.read_text()) if path.exists() else {}
    api = Telegram(os.environ['BOT_TOKEN'])
    try:
        channel = api.call('getChat', chat_id=os.environ.get('CHANNEL_ID', '@maxxie_films'))
    finally:
        api.close()
    username = channel.get('username', '')
    if channel.get('type') != 'channel' or not re.fullmatch(r'[A-Za-z0-9_]+', username):
        print('Nettoyage ignoré : le canal ne dispose pas d’un aperçu public.')
        return
    database = os.environ.get('DATABASE_URL') or os.environ.get(
        'DATABASE_PATH', '/var/lib/maxxie-films-bot/catalogue.sqlite3')
    store = Catalogue(database)
    with closing(store.db):
        updated, checked, removed = reconcile(store, channel['id'], username, state, int(time.time()))
    with tempfile.NamedTemporaryFile(mode='w', dir=directory, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(updated, stream)
            stream.flush()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    print(f'{checked} publications vérifiées, {len(removed)} fiches retirées.')
    for film_id, message_id in removed:
        print(f'Fiche {film_id} retirée après confirmation pour la publication {message_id}.')


if __name__ == '__main__':
    main()
