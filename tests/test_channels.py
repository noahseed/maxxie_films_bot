import unittest
from unittest.mock import Mock

from bot import Bot, verify_channel, film_title
from catalogue import Catalogue
from telegram_api import TelegramError


class ChannelTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.call.return_value = {'status': 'creator', 'message_id': 80}
        self.store = Catalogue(':memory:')
        self.bot = Bot(self.api, self.store, {1}, {2}, -100123)
        self.media = {'file_id': 'file', 'file_unique_id': 'unique'}

    def tearDown(self):
        self.store.db.close()

    def post(self, **fields):
        return {'chat': {'id': -100123, 'type': 'channel'},
                'message_id': 50, 'video': self.media, 'caption': 'Un film', **fields}

    def test_index_and_edit_without_posting_messages(self):
        self.bot.handle({'channel_post': self.post()})
        self.bot.handle({'edited_channel_post': self.post(caption='Nouveau titre')})
        self.assertEqual(self.store.search(), [(1, 'Nouveau titre')])
        self.assertEqual(self.store.channel_message(-100123, 1), 50)
        self.api.call.assert_not_called()

    def test_direct_duplicate_keeps_original_and_alerts_only_configured_admin(self):
        self.bot.admins.add(3)
        self.bot.notify_chat_id = 3
        self.bot.handle({'channel_post': self.post(caption='Marie - 2024')})
        duplicate = self.post(message_id=55, caption='Film renommé')
        self.bot.handle({'channel_post': duplicate})
        self.bot.handle({'edited_channel_post': duplicate})
        self.assertEqual(self.store.search(), [(1, 'Marie - 2024')])
        self.assertEqual(self.store.channel_message(-100123, 1), 50)
        self.assertIsNone(self.store.video_message(-100123, 55))
        self.assertEqual(self.api.call.call_count, 1)
        notice = self.api.call.call_args
        self.assertEqual(notice.args, ('sendMessage',))
        self.assertEqual(notice.kwargs['chat_id'], 3)
        self.assertIn('Marie - 2024', notice.kwargs['text'])
        buttons = notice.kwargs['reply_markup']['inline_keyboard']
        self.assertEqual([row[0]['url'] for row in buttons[:2]],
                         ['https://t.me/c/123/50', 'https://t.me/c/123/55'])

    def test_duplicate_demo_only_edits_private_notice(self):
        self.bot.duplicate_demo(1)
        for label in ('Supprimer le doublon', 'Annuler', 'Supprimer le doublon',
                      'Confirmer la suppression', 'Recommencer le test'):
            notice = self.api.call.call_args.kwargs
            self.assertIn('TEST', notice['text'])
            self.assertEqual(notice['chat_id'], 1)
            buttons = notice['reply_markup']['inline_keyboard']
            data = next(r[0]['callback_data'] for r in buttons if r[0]['text'] == label)
            self.assertTrue(data.startswith('demo_dup:'))
            self.bot.handle({'callback_query': {'from': {'id': 1}, 'id': 'demo', 'data': data,
                'message': {'chat': {'id': 1, 'type': 'private'}, 'message_id': 123,
                            'text': notice['text']}}})
            self.assertEqual(self.api.call.call_args.args, ('editMessageText',))
            self.assertEqual(self.api.call.call_args.kwargs['message_id'], 123)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM duplicate_alerts').fetchone()[0], 0)
        self.assertTrue(all(c.args[0] in ('sendMessage', 'editMessageText', 'answerCallbackQuery',
                                         'getChatMember') for c in self.api.call.call_args_list))

    def duplicate_button(self):
        self.bot.handle({'channel_post': self.post()})
        self.bot.handle({'channel_post': self.post(message_id=55)})
        button = self.api.call.call_args.kwargs['reply_markup']['inline_keyboard'][2][0]
        self.assertEqual(button['text'], 'Supprimer le doublon')
        self.assertLessEqual(len(button['callback_data'].encode()), 64)
        self.api.call.reset_mock()
        return button['callback_data']

    def click_duplicate(self, data, user=1):
        self.bot.handle({'callback_query': {'from': {'id': user}, 'id': 'query', 'data': data,
            'message': {'chat': {'id': user, 'type': 'private'}, 'message_id': 123}}})

    def deletions(self):
        return [c.kwargs for c in self.api.call.call_args_list if c.args[0] == 'deleteMessage']

    def request_confirmation(self, data):
        self.click_duplicate(data)
        self.assertFalse(self.deletions())
        notice = self.api.call.call_args.kwargs
        self.assertIn("Un film", notice['text'])
        self.assertIn("55", notice['text'])
        self.assertIn("50", notice['text'])
        buttons = notice['reply_markup']['inline_keyboard']
        self.assertEqual([r[0]['text'] for r in buttons[2:]],
                         ['Annuler', 'Confirmer la suppression'])
        return buttons[2][0]['callback_data'], buttons[3][0]['callback_data']

    def test_cancel_invalidates_confirmation_and_allows_new_request(self):
        data = self.duplicate_button()
        self.click_duplicate(data.replace('deldup:', 'confirmdup:'))
        cancel, confirm = self.request_confirmation(data)
        self.click_duplicate(data)
        self.click_duplicate(cancel)
        result = self.api.call.call_args.kwargs
        self.assertIn('annulée', result['text'])
        new_data = result['reply_markup']['inline_keyboard'][2][0]['callback_data']
        self.assertNotEqual(data, new_data)
        self.click_duplicate(confirm)
        _, new_confirm = self.request_confirmation(new_data)
        self.click_duplicate(confirm)
        self.assertFalse(self.deletions())
        self.click_duplicate(new_confirm)
        self.assertEqual(self.deletions(), [{'chat_id': -100123, 'message_id': 55}])

    def test_delete_duplicate_once_after_restart(self):
        data = self.duplicate_button()
        self.bot = Bot(self.api, self.store, {1}, set(), -100123, notify_chat_id=1)
        self.api.call.side_effect = lambda method, **kw: (
            {'status': 'creator'} if method == 'getChatMember' else True)
        _, data = self.request_confirmation(data)
        self.bot = Bot(self.api, self.store, {1}, set(), -100123, notify_chat_id=1)
        self.click_duplicate(data)
        self.assertEqual(self.api.call.call_args.args, ('editMessageText',))
        result = self.api.call.call_args.kwargs
        self.assertEqual((result['chat_id'], result['message_id']), (1, 123))
        self.assertIn('Doublon supprimé', result['text'])
        self.assertEqual([r[0]['url'] for r in result['reply_markup']['inline_keyboard']],
                         ['https://t.me/c/123/50'])
        self.click_duplicate(data)
        self.assertEqual(self.deletions(), [{'chat_id': -100123, 'message_id': 55}])
        self.assertEqual(self.store.channel_message(-100123, 1), 50)
        self.assertEqual(self.store.search(), [(1, 'Un film')])

    def test_delete_duplicate_rejects_other_admin_and_forged_target(self):
        self.bot.notify_chat_id = 1
        self.bot.admins.add(2)
        data = self.duplicate_button()
        self.click_duplicate(data, 2)
        self.click_duplicate('deldup:50')
        _, data = self.request_confirmation(data)
        self.click_duplicate(data, 2)
        self.assertFalse(self.deletions())
        self.click_duplicate(data)
        self.assertEqual(self.deletions(), [{'chat_id': -100123, 'message_id': 55}])

    def test_edited_duplicate_invalidates_button(self):
        _, data = self.request_confirmation(self.duplicate_button())
        self.bot.handle({'edited_channel_post': self.post(message_id=55, caption='Autre titre')})
        self.click_duplicate(data)
        self.assertFalse(self.deletions())

    def test_missing_original_invalidates_button(self):
        _, data = self.request_confirmation(self.duplicate_button())
        self.store.remove(1)
        self.click_duplicate(data)
        self.assertFalse(self.deletions())

    def test_indexed_duplicate_invalidates_button(self):
        _, data = self.request_confirmation(self.duplicate_button())
        other = self.store.add(dict(file_unique_id='other', file_id='other'), 'video', 'Autre')
        self.store.link_channel(-100123, other, 55)
        self.click_duplicate(data)
        self.assertFalse(self.deletions())

    def test_expired_alert_cannot_delete(self):
        _, data = self.request_confirmation(self.duplicate_button())
        self.store.db.execute('UPDATE duplicate_alerts SET expires_at=0')
        self.click_duplicate(data)
        self.assertFalse(self.deletions())

    def test_failed_duplicate_deletion_preserves_original(self):
        _, data = self.request_confirmation(self.duplicate_button())
        def telegram(method, **kw):
            if method == 'deleteMessage':
                raise TelegramError(403)
            return {'status': 'creator'}
        self.api.call.side_effect = telegram
        self.click_duplicate(data)
        self.assertIn('non confirmée', self.api.call.call_args.kwargs['text'])
        self.assertEqual(self.store.channel_message(-100123, 1), 50)
        self.click_duplicate(data)
        self.assertEqual(len(self.deletions()), 1)

    def test_direct_duplicate_document_by_title_and_distinct_remake(self):
        self.bot.handle({'channel_post': self.post(caption='La Guerre des mondes - 1953')})
        doc = dict(file_unique_id='other', file_id='new', mime_type='video/mp4',
                   file_name='La.Guerre.des.Mondes.1953.1080p.mp4')
        post = self.post(message_id=51, caption='', document=doc)
        del post['video']
        self.bot.handle({'channel_post': post})
        self.assertEqual(self.api.call.call_args.kwargs['chat_id'], 1)
        self.assertEqual(len(self.store.search()), 1)
        self.api.call.reset_mock()
        self.bot.handle({'channel_post': dict(post, caption='La Guerre des mondes - 2005', message_id=52)})
        self.assertEqual(len(self.store.search()), 2)
        self.api.call.assert_not_called()

    def test_channel_echo_of_bot_publication_does_not_alert(self):
        film = self.store.add(self.media, 'video', 'Un film')
        self.store.link_channel(-100123, film, 50)
        self.bot.handle({'channel_post': self.post()})
        self.api.call.assert_not_called()
        self.assertEqual(self.store.channel_message(-100123, film), 50)

    def test_other_channel_is_ignored(self):
        self.bot.handle({'channel_post': self.post(chat={'id': -100999, 'type': 'channel'})})
        self.assertEqual(self.store.search(), [])

    def test_filename_is_used_and_published_automatically_once(self):
        self.api.call.side_effect = lambda method, **kw: (
            {'status': 'creator'} if method == 'getChatMember' else {'message_id': 80})
        update = {'message': {'from': {'id': 1}, 'chat': {'id': 1, 'type': 'private'},
            'video': {**self.media, 'file_name': 'Mon Film.MP4'}, 'caption': 'Autre légende'}}
        self.bot.handle(update)
        self.bot.handle(update)
        sends = [c for c in self.api.call.call_args_list if c.args[0] == 'sendVideo']
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0].kwargs, {'chat_id': -100123, 'video': 'file', 'caption': 'Mon Film'})
        self.assertEqual(self.store.search(), [(1, 'Mon Film')])

    def test_title_removes_only_final_mp4_suffix(self):
        self.assertEqual(film_title({}, {'file_name': 'Film.mp4.version.mp4'}), 'Film.mp4.version')
        self.assertEqual(film_title({}, {'file_name': 'Film.mkv'}), 'Film.mkv')
        self.assertEqual(film_title({'caption': 'Titre de secours'}, {}), 'Titre de secours')

    def test_document_filename_is_published_without_caption(self):
        self.api.call.side_effect = lambda method, **kw: (
            {'status': 'creator'} if method == 'getChatMember' else {'message_id': 80})
        self.bot.handle({'message': {'from': {'id': 1}, 'chat': {'id': 1, 'type': 'private'},
            'document': {**self.media, 'mime_type': 'video/mp4', 'file_name': 'Un film.mp4'}}})
        sends = [c for c in self.api.call.call_args_list if c.args[0] == 'sendDocument']
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0].kwargs['caption'], 'Un film')

    def test_video_without_name_or_caption_is_not_published(self):
        self.bot.handle({'message': {'from': {'id': 1}, 'chat': {'id': 1, 'type': 'private'},
                                     'video': self.media}})
        self.assertEqual(self.store.search(), [])
        self.assertEqual(self.api.call.call_args.args[0], 'sendMessage')

    def test_admin_can_index_forwarded_history_without_republishing(self):
        self.bot.handle({'message': {'from': {'id': 1}, 'chat': {'id': 1, 'type': 'private'},
            'video': self.media, 'caption': 'Ancien film',
            'forward_origin': {'type': 'channel', 'chat': {'id': -100123}, 'message_id': 20}}})
        self.assertEqual(self.store.channel_message(-100123, 1), 20)
        self.assertEqual(len([c for c in self.api.call.call_args_list if c.args[0] == "sendMessage"]), 1)
        self.assertEqual(self.api.call.call_args.args[0], 'sendMessage')

    def test_publish_checks_channel_rights_and_prevents_duplicate(self):
        self.store.add(self.media, 'video', 'Un film')
        self.api.call.side_effect = lambda method, **kw: (
            {'status': 'creator'} if method == 'getChatMember' else {'message_id': 80})
        self.bot.publish(1, '1')
        self.bot.publish(1, '1')
        sends = [c for c in self.api.call.call_args_list if c.args[0] == 'sendVideo']
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0].kwargs['chat_id'], -100123)
        notice = self.api.call.call_args.kwargs
        self.assertIn('Un film', notice['text'])
        self.assertEqual(notice['reply_markup']['inline_keyboard'][0][0]['url'],
                         'https://t.me/c/123/80')

    def test_duplicate_upload_preserves_published_title_and_links_to_original(self):
        film_id = self.store.add(self.media, 'video', 'Titre original')
        self.store.link_channel(-100123, film_id, 42)
        self.bot.handle({'message': {'from': {'id': 1}, 'chat': {'id': 1, 'type': 'private'},
            'video': {**self.media, 'file_name': 'Nouveau nom.mp4'}}})
        self.assertEqual(self.store.get(film_id)[2], 'Titre original')
        self.assertEqual(len([c for c in self.api.call.call_args_list if c.args[0] == "sendMessage"]), 1)
        notice = self.api.call.call_args
        self.assertEqual(notice.args[0], 'sendMessage')
        self.assertIn('Titre original', notice.kwargs['text'])
        self.assertEqual(notice.kwargs['reply_markup']['inline_keyboard'][0][0]['url'],
                         'https://t.me/c/123/42')

    def test_duplicate_document_without_title_is_recognized(self):
        film_id = self.store.add(self.media, 'video', 'Film connu')
        self.store.link_channel(-100123, film_id, 42)
        self.bot.handle({'message': {'from': {'id': 1}, 'chat': {'id': 1, 'type': 'private'},
            'document': {**self.media, 'mime_type': 'video/mp4'}}})
        self.assertIn('déjà disponible', self.api.call.call_args.kwargs['text'])

    def test_reencoded_film_warns_before_insert_for_video_and_document(self):
        title = "L'Associé du diable - 1997"
        original = self.store.add(self.media, 'video', title)
        self.store.link_channel(-100123, original, 226)
        for kind in ('video', 'document'):
            self.api.call.reset_mock()
            self.bot.handle({'message': {'from': {'id': 1}, 'chat': {'id': 1, 'type': 'private'},
                kind: {'file_id': 'other', 'file_unique_id': 'new', 'mime_type': 'video/mp4',
                       'file_name': 'L’ASSOCIE_du.diable (1997) 1080p.VF.x264.mkv'}}})
            self.assertEqual(self.store.search(), [(original, title)])
            self.assertEqual([c.args[0] for c in self.api.call.call_args_list if c.args[0] != 'getChatMember'], ['sendMessage'])
            notice = self.api.call.call_args
            self.assertEqual(notice.args, ('sendMessage',))
            self.assertEqual(notice.kwargs['chat_id'], 1)
            self.assertIn(title, notice.kwargs['text'])
            self.assertEqual(notice.kwargs['reply_markup']['inline_keyboard'][0][0]['url'],
                             'https://t.me/c/123/226')

    def test_initials_with_or_without_periods(self):
        film = self.store.add(self.media, 'video', "L'I.A. du mal - 2024")
        self.store.link_channel(-100123, film, 467)
        self.assertEqual(self.store.published_title(-100123, "L’IA du mal (2024)")[2], 467)

    def test_publish_rechecks_title_for_previously_saved_film(self):
        first = self.store.add(self.media, 'video', 'Marie - 2024')
        second = self.store.add({'file_id': 'new', 'file_unique_id': 'new'}, 'video', 'Marie 2024')
        self.store.link_channel(-100123, first, 293)
        self.bot.publish(1, str(second))
        self.assertEqual([c.args[0] for c in self.api.call.call_args_list],
                         ['getChatMember', 'sendMessage'])
        self.assertIn('https://t.me/c/123/293', str(self.api.call.call_args))
        self.assertIsNone(self.store.channel_message(-100123, second))

    def test_duplicate_title_respects_channel_year_and_sequels(self):
        original = self.store.add(self.media, 'video', 'La Guerre des mondes - 1953')
        self.store.link_channel(-100123, original, 452)
        lookup = self.store.published_title
        self.assertEqual(lookup(-100123, 'La guerre des mondes')[2], 452)
        self.assertIsNone(lookup(-100999, 'La Guerre des mondes - 1953'))
        self.assertIsNone(lookup(-100123, 'La Guerre des mondes 2 - 1953'))
        self.bot.handle({'message': {'from': {'id': 1}, 'chat': {'id': 1, 'type': 'private'},
            'video': {'file_id': 'new', 'file_unique_id': 'new',
                      'file_name': 'La Guerre des mondes - 2005.mp4'}}})
        self.assertEqual(lookup(-100123, 'La guerre des mondes 2005')[2], 80)
        self.assertIsNone(lookup(-100123, 'La guerre des mondes'))

    def test_same_title_different_file_is_not_treated_as_exact_duplicate(self):
        film_id = self.store.add(self.media, 'video', 'Un film')
        self.store.link_channel(-100123, film_id, 42)
        self.assertIsNone(self.store.published_file(-100123, 'another-file'))
        self.assertIsNone(self.store.published_file(-100999, self.media['file_unique_id']))

    def test_admin_without_channel_rights_cannot_publish(self):
        self.store.add(self.media, 'video', 'Un film')
        self.api.call.return_value = {'status': 'member'}
        self.bot.publish(1, '1')
        self.assertFalse(any(c.args[0] == 'sendVideo' for c in self.api.call.call_args_list))

    def test_reader_cannot_publish(self):
        self.store.add(self.media, 'video', 'Un film')
        self.bot.handle({'message': {'from': {'id': 2}, 'chat': {'id': 2, 'type': 'private'},
                                     'text': '/publier 1'}})
        self.assertFalse(any(c.args[0] == "sendVideo" for c in self.api.call.call_args_list))

    def test_verification_rejects_groups_and_missing_rights(self):
        self.api.call.return_value = {'id': -100123, 'type': 'supergroup'}
        with self.assertRaises(ValueError):
            verify_channel(self.api, 123, '@maxxie_films')
        self.api.call.side_effect = [{'id': -100123, 'type': 'channel'},
                                     {'status': 'administrator', 'can_post_messages': False}]
        with self.assertRaises(ValueError):
            verify_channel(self.api, 123, '@maxxie_films')

    def test_verification_returns_numeric_id(self):
        self.api.call.side_effect = [{'id': -100123, 'type': 'channel'},
                                     {'status': 'administrator', 'can_post_messages': True}]
        self.assertEqual(verify_channel(self.api, 123, '@maxxie_films'), -100123)


if __name__ == '__main__':
    unittest.main()
