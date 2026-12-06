from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

from bot import process_pending_updates
from catalogue import Catalogue
from telegram_api import TelegramError


class InboxTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "inbox.sqlite3"
        self.store = self.open_store()

    def open_store(self):
        store = Catalogue(self.path)
        self.addCleanup(store.db.close)
        return store

    def test_batch_survives_restart_without_replaying_interrupted_work(self):
        self.store.enqueue_updates([{"update_id": 12}, {"update_id": 14}])
        self.assertEqual(self.store.offset(), 15)
        self.assertEqual(self.store.claim_update(), {"update_id": 12})
        restarted = self.open_store()
        self.assertEqual(restarted.start_inbox(), 1)
        restarted.enqueue_updates([{"update_id": 12}])
        self.assertEqual(restarted.offset(), 15)
        self.assertEqual(restarted.claim_update(), {"update_id": 14})
        restarted.finish_update(14)
        self.assertIsNone(restarted.claim_update())

    def test_bad_batch_does_not_confirm_or_store_any_update(self):
        with self.assertRaises(KeyError):
            self.store.enqueue_updates([{"update_id": 12}, {}])
        self.assertEqual(self.store.offset(), 0)
        self.assertIsNone(self.store.claim_update())

    def test_telegram_error_does_not_replay_a_possibly_executed_write(self):
        self.store.enqueue_updates([{"update_id": 12}, {"update_id": 14}])
        bot = Mock()
        bot.handle.side_effect = [TelegramError(0), None]
        with self.assertLogs("maxxie-films", level="WARNING"):
            process_pending_updates(bot, self.store, threading.Event())
        self.assertEqual([x.args[0]["update_id"] for x in bot.handle.call_args_list], [12, 14])
        self.assertIsNone(self.store.claim_update())

    def test_old_payload_is_discarded(self):
        with patch("catalogue.time.time", return_value=1000):
            self.store.enqueue_updates([{"update_id": 12}])
        with patch("catalogue.time.time", return_value=87400):
            self.assertIsNone(self.store.claim_update())
        self.assertEqual(self.store.offset(), 13)
