"""Tests autonomes du contrôleur, sans accès réseau."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import auto_deploy as controller
import alerts


class AlertTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for override in (patch.object(alerts, "STATE", Path(tmp.name)),
                         patch.dict(alerts.os.environ, {"ADMIN_USER_IDS": "123"}, clear=True)):
            override.start()
            self.addCleanup(override.stop)
        self.client = Mock()
        self.client.call.return_value = {"chat": {"type": "private", "id": 123}}

    def test_duplicates_and_recovery(self):
        for _ in range(2):
            alerts.record("blocked", "Tests", "abc", "7/1")
        alerts.record("ok", "Terminé", "abc", "7/2")
        alerts.flush(self.client)
        alerts.flush(self.client)
        self.assertEqual(self.client.call.call_count, 2)
        for call in self.client.call.call_args_list:
            self.assertEqual(call.kwargs["chat_id"], 123)
            self.assertIn("/runs/7", call.kwargs["text"])

    def test_retry(self):
        alerts.record("failed", "Erreur")
        self.client.call.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            alerts.flush(self.client)
        self.client.call.side_effect = None
        alerts.flush(self.client)
        self.assertEqual(self.client.call.call_count, 2)

    def test_unsafe_destination(self):
        for value in ("-123", "456"):
            with patch.dict(alerts.os.environ, {"NOTIFY_CHAT_ID": value}):
                with self.assertRaises(ValueError):
                    alerts.recipient()

    def test_wait_then_block(self):
        run = dict(id=7, run_attempt=1, head_sha="abc", head_branch="main", event="push",
                   head_repository={"full_name": controller.REPO}, status="in_progress")
        with patch.object(controller, "api", return_value={"workflow_runs": [run]}):
            self.assertFalse(controller.approved("abc", {}))
            run.update(status="completed", conclusion="failure")
            with self.assertRaises(controller.Blocked):
                controller.approved("abc", {})


if __name__ == "__main__":
    result = unittest.main(exit=False).result
    if result.testsRun < 4 or result.skipped or result.expectedFailures or not result.wasSuccessful():
        raise SystemExit("Tests des alertes incomplets ou en échec")
