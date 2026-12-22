import unittest
from unittest.mock import AsyncMock
from types import SimpleNamespace
from pathlib import Path
from tempfile import TemporaryDirectory
from io import BytesIO

try:
    import thumbnails as worker
except ModuleNotFoundError as exc:
    if exc.name not in ('telethon', 'PIL', 'psycopg'):
        raise
    raise unittest.SkipTest('Dépendances du service de miniatures')


class ThumbnailTests(unittest.IsolatedAsyncioTestCase):
    def test_queue(self):
        rows = [(1, 2, 'A'), (2, 3, 'B'), (3, 4, 'C'), (4, 5, 'D')]
        state = {'-1/1': dict(film=2, done=True), '-1/2': dict(film=3, retry=20),
                 '-1/3': dict(film=1, done=True)}
        self.assertEqual([x[1] for x in worker.pending(rows, state, -1, 10)], [3, 4])
        self.assertEqual([x[1] for x in worker.pending(rows, state, -1, 21)], [2, 3, 4])

    async def test_check_and_skip(self):
        client = AsyncMock()
        video = SimpleNamespace(thumbs=[], size=20_000_000)
        msg = SimpleNamespace(id=1, message='Titre\n\nRésumé', video=video,
                              media=SimpleNamespace(video_cover=object()))
        client.get_messages.return_value = msg
        buf = BytesIO()
        worker.Image.new('RGB', (400, 600), 'red').save(buf, 'JPEG')
        client.download_media.return_value = buf.getvalue()
        with TemporaryDirectory() as folder:
            args = client, object(), 1, 'Titre', Path(folder)
            self.assertEqual(await worker.update(*args, check=True), 'pending')
            video.thumbs = [worker.types.PhotoSize('m', 213, 320, 1000)]
            self.assertEqual(await worker.update(*args), 'already')
            msg.media.video_cover = None
            self.assertEqual(await worker.update(*args), 'missing_cover')
            msg.message = 'Autre'
            self.assertEqual(await worker.update(*args), 'mismatch')
        client.assert_not_called()
        client.upload_file.assert_not_called()
