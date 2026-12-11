from io import BytesIO
import unittest
from unittest.mock import patch

from catalogue import Catalogue
from reconcile_catalogue import publication_status, reconcile


class ReconcileCatalogueTests(unittest.TestCase):
    def setUp(self):
        self.store = Catalogue(':memory:')
        self.addCleanup(self.store.db.close)
        self.missing = self.add('missing', 10)
        self.present = self.add('present', 11)
        self.store.queue_posters(-1001)
        self.store.queue_synopses(-1001)
        self.store.save_metadata(self.missing, {'checked': True})

    def add(self, name, message):
        film = self.store.add({'file_id': name, 'file_unique_id': name}, 'video', name)
        self.store.link_channel(-1001, film, message)
        return film

    def scan(self, state, now, status='missing', witness='present'):
        return reconcile(self.store, -1001, 'channel', state, now,
                         probe=lambda _, mid: status if mid == 10 else witness)

    def test_purges_only_after_three_spaced_confirmations(self):
        state, _, _ = self.scan({}, 1000)
        state, _, _ = self.scan(state, 1001)
        state, _, _ = self.scan(state, 1300)
        self.assertIsNotNone(self.store.get(self.missing))
        _, checked, removed = self.scan(state, 1600)
        self.assertEqual((checked, removed), (2, [(self.missing, 10)]))
        self.assertIsNone(self.store.get(self.missing))
        self.assertEqual(self.store.metadata(self.missing), {})
        self.assertIsNone(self.store.video_message(-1001, 10))
        self.assertIsNotNone(self.store.get(self.present))

    def test_clears_confirmation_after_inconclusive_check_or_failed_witness(self):
        for status, witness in ((None, 'present'), ('missing', 'missing')):
            with self.subTest(status=status, witness=witness):
                state, _, _ = self.scan({}, 1000)
                state, _, _ = self.scan(state, 1300, status, witness)
                self.assertEqual(state['pending'], {})
                state, _, _ = self.scan(state, 1600)
                _, _, removed = self.scan(state, 1900)
                self.assertEqual(removed, [])

    def test_keeps_a_film_linked_to_another_publication(self):
        self.store.link_channel(-1002, self.missing, 20)
        state, _, _ = self.scan({}, 1000)
        state, _, _ = self.scan(state, 1300)
        _, _, removed = self.scan(state, 1600)
        self.assertEqual(removed, [])
        self.assertEqual(self.store.channel_message(-1002, self.missing), 20)

    def test_classifies_only_explicit_telegram_widget_responses(self):
        for body, expected in (
            (b'<div data-post="channel/10">', 'present'),
            (b'<div class="tgme_widget_message_error" dir="auto">Post not found</div>', 'missing'),
            (b'<div>Post not found</div>', None),
            (b'<div data-post="channel/11">', None),
        ):
            with self.subTest(body=body), patch('reconcile_catalogue.urlopen') as open_url:
                response = open_url.return_value.__enter__.return_value
                response.status = 200
                response.geturl.return_value = 'https://t.me/channel/10?embed=1&mode=tme'
                response.read.side_effect = BytesIO(body).read
                self.assertEqual(publication_status('channel', 10), expected)
