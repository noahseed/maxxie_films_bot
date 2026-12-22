import argparse
import asyncio
from io import BytesIO
import json
import shutil
import tempfile
import psycopg
import os
from pathlib import Path
import secrets
import time

from PIL import Image, ImageChops, ImageStat


from telethon import errors, TelegramClient, functions, types, utils
from telethon.sessions import MemorySession


PART = 512 * 1024
LANES = 3
MAX_SIZE = 2000 * 1024 * 1024
STATE = Path("/var/lib/maxxie-films-thumbnails/state.json")


def image_error(path, data):
    with Image.open(path) as expected, Image.open(BytesIO(data)) as actual:
        expected = expected.convert("RGB").resize((64, 64))
        actual = actual.convert("RGB").resize((64, 64))
        return sum(ImageStat.Stat(ImageChops.difference(expected, actual)).mean) / 3


async def thumbnail_error(client, document, path):
    sizes = [size for size in document.thumbs or []
             if isinstance(size, (types.PhotoSize, types.PhotoSizeProgressive))]
    if not sizes:
        return None
    size = max(sizes, key=lambda item: item.w * item.h)
    data = await client.download_media(document, file=bytes, thumb=size)
    return image_error(path, data) if data else None


def progress(label, message_id, size):
    last_shown = 0

    def report(count):
        nonlocal last_shown
        now = time.monotonic()
        if now - last_shown >= 25 or count == size:
            print(f"{message_id} {label} {count * 100 // size} %", flush=True)
            last_shown = now

    return report


async def download(client, message, path):
    size = message.video.size
    done = 0
    report = progress("lecture", message.id, size)
    with path.open("w+b") as output:
        async def lane(index):
            nonlocal done
            offset = index * PART
            stride = LANES * PART
            limit = (size - offset + stride - 1) // stride
            stream = client.iter_download(
                message.video, offset=offset, stride=stride, limit=limit,
                request_size=PART, chunk_size=PART, file_size=size,
            )
            async with stream:
                async for data in stream:
                    expected = min(PART, size - offset)
                    if len(data) < expected:
                        raise ValueError(f"Bloc vidéo incomplet à {offset}: {len(data)}/{expected}")
                    data = data[:expected]
                    if os.pwrite(output.fileno(), data, offset) != expected:
                        raise IOError("Écriture incomplète")
                    done += expected
                    report(done)
                    offset += stride

        async with asyncio.TaskGroup() as group:
            for index in range(min(LANES, (size + PART - 1) // PART)):
                group.create_task(lane(index))
        if not (done == size and path.stat().st_size == size):
            raise IOError("Vidéo téléchargée incomplète")


async def upload(client, message, path):
    size = path.stat().st_size
    parts = (size + PART - 1) // PART
    file_id = secrets.randbits(63)
    done = 0
    report = progress("envoi", message.id, size)
    with path.open("rb") as source:
        async def lane(index):
            nonlocal done
            for part in range(index, parts, LANES):
                data = os.pread(source.fileno(), PART, part * PART)
                if not (len(data) == min(PART, size - part * PART)):
                    raise IOError("Contrôle du transfert impossible")
                ok = await client(functions.upload.SaveBigFilePartRequest(
                    file_id=file_id, file_part=part, file_total_parts=parts, bytes=data))
                if not (ok):
                    raise IOError("Telegram a refusé un bloc vidéo")
                done += len(data)
                report(done)

        async with asyncio.TaskGroup() as group:
            for index in range(min(LANES, parts)):
                group.create_task(lane(index))
        if not (done == size):
            raise IOError("Vidéo envoyée incomplète")
    return types.InputFileBig(file_id, parts, f"video-{message.id}.mp4")


async def update(client, entity, mid, title, folder, check=False):
    old = await client.get_messages(entity, ids=mid)
    if not old or old.id != mid or not old.video or (old.message or "").strip().partition("\n")[0].strip() != title:
        return "mismatch"
    old_cover = getattr(old.media, "video_cover", None)
    if not old_cover:
        return "missing_cover"
    path = folder / "thumb.jpg"
    data = await client.download_media(old_cover, file=bytes)
    with Image.open(BytesIO(data)) as image:
        image.thumbnail((320, 320))
        image.convert("RGB").save(path, quality=91)
    error = await thumbnail_error(client, old.video, path)
    if error is not None and error < 5:
        return "already"
    if not 0 < old.video.size <= MAX_SIZE:
        return "size"
    if check:
        return "pending"
    if shutil.disk_usage(folder).free < old.video.size + 2**30:
        return "disk"
    source = folder / "video.mp4"
    try:
        await download(client, old, source)
        if old.video.size <= 10 * 1024 * 1024:
            file = await client.upload_file(source)
        else:
            file = await upload(client, old, source)
        thumb = await client.upload_file(path)
        cover = utils.get_input_photo(old_cover)
        uploaded = await client(functions.messages.UploadMediaRequest(
            peer=entity, media=types.InputMediaUploadedDocument(
                file=file, mime_type=old.video.mime_type, attributes=old.video.attributes,
                thumb=thumb, video_cover=cover, spoiler=old.media.spoiler)))
        if not isinstance(uploaded, types.MessageMediaDocument) or uploaded.document.size != old.video.size:
            return "upload_mismatch"
        error = await thumbnail_error(client, uploaded.document, path)
        if error is None or error >= 5:
            return "thumbnail_rejected"
        current = await client.get_messages(entity, ids=mid)
        if not current or not current.video or current.video.id != old.video.id or current.message != old.message or current.edit_date != old.edit_date or getattr(current.media.video_cover, "id", None) != old_cover.id:
            return "changed"
        await client(functions.messages.EditMessageRequest(
            peer=entity, id=mid, message=old.message, entities=old.entities,
            media=types.InputMediaDocument(id=utils.get_input_document(uploaded.document),
                                          video_cover=cover, spoiler=old.media.spoiler),
            reply_markup=old.reply_markup, invert_media=old.invert_media))
        confirmed = await client.get_messages(entity, ids=mid)
        if not (confirmed.id == mid and confirmed.message == old.message and confirmed.video.id == uploaded.document.id):
            raise IOError("Contrôle du transfert impossible")
        if not (not cover or confirmed.media.video_cover.id == old_cover.id):
            raise IOError("Contrôle du transfert impossible")
        error = await thumbnail_error(client, confirmed.video, path)
        return "updated" if error is not None and error < 5 else "verify_failed"
    finally:
        source.unlink(missing_ok=True)


def jobs(channel):
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        return db.execute("""
            SELECT c.message_id, c.film_id, f.title
            FROM channel_films c JOIN films f ON f.id=c.film_id
            JOIN poster_jobs p USING (channel_id,message_id,film_id)
            WHERE c.channel_id=%s AND f.kind='video' AND p.status='covered'
            ORDER BY c.message_id
        """, (channel,)).fetchall()


def pending(rows, state, channel, now):
    for mid, film, title in rows:
        key = f"{channel}/{mid}"
        entry = state.get(key, {})
        if entry.get("film") == film and (entry.get("done") or entry.get("retry", 0) > now):
            continue
        yield key, mid, film, title


async def run(check_id=None):
    channel = int(os.environ["THUMBNAIL_CHANNEL_ID"])
    if check_id is None:
        for stale in Path("/var/cache/maxxie-films-thumbnails").glob("transfer-*"):
            shutil.rmtree(stale)
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    rows = jobs(channel)
    todo = list(pending(rows, state, channel, time.time()))
    if check_id is not None:
        todo = [row for row in pending(rows, {}, channel, 0) if row[1] == check_id]
        if not todo:
            raise ValueError("Fiche absente")
    if not todo:
        return
    client = TelegramClient(MemorySession(), int(os.environ["TELEGRAM_API_ID"]),
                            os.environ["TELEGRAM_API_HASH"], receive_updates=False)
    try:
        await client.start(bot_token=os.environ["BOT_TOKEN"])
        entity = await client.get_entity(os.getenv("CHANNEL_ID", "@maxxie_films"))
        if not entity.broadcast or utils.get_peer_id(entity) != channel:
            raise ValueError("Canal inattendu")
        for key, mid, film, title in todo[:5]:
            try:
                with tempfile.TemporaryDirectory(prefix="transfer-") as folder:
                    result = await update(client, entity, mid, title, Path(folder), check_id is not None)
            except Exception as exc:
                result = type(exc).__name__
                if isinstance(exc, errors.FloodWaitError):
                    await asyncio.sleep(exc.seconds)
                    return
            print(mid, result, flush=True)
            if check_id is not None:
                return
            state[key] = dict(film=film, done=result in ("already", "updated"),
                              retry=time.time() + 3600)
            tmp = STATE.with_suffix(".tmp")
            tmp.write_text(json.dumps(state))
            tmp.replace(STATE)
    finally:
        await client.disconnect()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", type=int)
    args = parser.parse_args()
    asyncio.run(run(args.check))
