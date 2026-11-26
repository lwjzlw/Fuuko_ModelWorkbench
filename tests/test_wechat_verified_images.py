from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from hashlib import md5
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

import wechat_verified_images as images
from wechat_media_cache import copy_media


def picture(color='red', fmt='PNG'):
    buf = BytesIO()
    Image.new('RGB', (41, 29), color).save(buf, format=fmt)
    return buf.getvalue()


def entry(content, second=3, lid=1):
    return ({'category': 'image', 'chat': 'chat', 'sender_display': 'sender',
             'time': int(datetime(2026, 11, 20, 20, 56, second).timestamp()), 'local_id': lid,
             '_image_digests': [md5(content).hexdigest()], 'text': 'missing'}, None)


class VerifiedImagesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.account = self.base / 'wx-account'
        self.data = self.base / 'data'
        self.source = self.base / 'imports'
        self.source.mkdir()

    def bind(self, rows, directory=None):
        return images.bind_cached(self.data, self.account, 'chat', rows, directory)

    def test_imports_exact_bytes_once_reuses_and_exports(self):
        jpeg = picture(fmt='JPEG')
        (self.source / 'unrelated.jpg').write_bytes(picture('blue'))
        (self.source / 'arbitrary-name.PNG').write_bytes(jpeg)
        rows = [entry(jpeg), entry(jpeg, lid=2)]
        stats = self.bind(rows, self.source)
        self.assertEqual((stats['imported'], stats['remaining']), (2, 0))
        media = rows[0][1]
        self.assertEqual(media.path, rows[1][1].path)
        self.assertEqual(media.path.suffix, '.jpg')
        self.assertEqual(list(media.account.iterdir()), [media.path])
        self.assertEqual(copy_media(media, self.base / 'export').read_bytes(), jpeg)
        self.assertEqual(self.bind([entry(jpeg)])['cache_hits'], 1)
        self.assertEqual(images.bind_cached(self.data, self.base/'other-account', 'chat', [entry(jpeg)])['cache_hits'], 0)

    def test_imports_gif_and_webp_without_transcoding(self):
        for fmt in ('GIF', 'WEBP'):
            with self.subTest(fmt=fmt):
                raw = picture(fmt=fmt)
                (self.source / ('image.' + fmt.lower())).write_bytes(raw)
                rows = [entry(raw)]
                self.assertEqual(self.bind(rows, self.source)['imported'], 1)
                self.assertEqual(rows[0][1].path.read_bytes(), raw)

    def test_exact_format_nonrecursive_scope_and_corrupt_cache(self):
        expected = picture()
        broken = b'\x89PNG\r\n\x1a\ninvalid'
        unsupported = picture(fmt='BMP')
        (self.source / 'broken.png').write_bytes(broken)
        (self.source / 'other.png').write_bytes(unsupported)
        (self.source / 'deeper').mkdir()
        (self.source / 'deeper' / 'real.png').write_bytes(expected)
        rows = [entry(broken), entry(expected, lid=2), entry(unsupported, lid=3)]
        self.assertEqual(self.bind(rows, self.source)['remaining'], 3)
        (self.source / 'real.png').write_bytes(expected)
        self.bind(rows, self.source)
        cached = rows[1][1].path
        cached.write_bytes(picture('blue'))
        self.assertEqual(self.bind([entry(expected)])['cache_hits'], 0)
        newer = [entry(expected)]
        self.assertEqual(self.bind(newer, self.source)['imported'], 1)
        self.assertEqual(cached.read_bytes(), expected)

    def test_accountless_standalone_snapshot_only_references_readonly_source(self):
        raw = picture()
        orig = self.source / 'a.png'
        orig.write_bytes(raw)
        rows = [entry(raw)]
        stats = images.bind_cached(self.data, None, 'chat', rows, self.source)
        self.assertEqual((stats['imported'], rows[0][1].path, self.data.exists()), (1, orig, False))
        self.assertEqual(copy_media(rows[0][1], self.base/'out').read_bytes(), raw)

    def test_preexisting_image_and_foreign_chat_are_preserved(self):
        raw = picture()
        rows = [entry(raw)]
        rows[0] = (rows[0][0], Mock(kind='image'))
        foreign = entry(raw)
        foreign[0]['chat'] = 'other'
        rows.append(foreign)
        self.assertEqual(self.bind(rows, self.source)['remaining'], 0)
        self.assertIsNone(rows[1][1])

    def test_save_and_partial_import_requires_local_id_and_actual_xml_digest(self):
        good = picture()
        rows = [entry(good, 20, 4), entry(picture('yellow'), 10, 5), entry(picture('blue'), 2, 6)]
        def save(directory, batch, *, limit, expected_viewer, expected_local_ids, on_saved):
            self.assertEqual((limit, expected_viewer), (3, 77))
            self.assertEqual(expected_local_ids, {s: n for s, n in zip(batch, (4, 5, 6))})
            records = []
            for i, (raw, local_id) in enumerate([(good, 4), (good, 5), (picture('blue'), 777)]):
                path = directory / (str(i)+'.png')
                path.write_bytes(raw)
                records.append({'timestamp': batch[i], 'suggested_local_id': local_id,
                                'md5': rows[i][0]['_image_digests'][0], 'path': str(path)})
                on_saved(records[-1])
            return {'items': records, 'stop_reason': ''}
        with patch.object(images, 'open_chat_image', return_value=77) as opened, \
             patch.object(images, '_Viewer') as backend, patch.object(images, '_close_owned', return_value=True) as closed, \
             patch.object(images, 'save_viewer_images', side_effect=save):
            backend.return_value.viewer.return_value = (77, 42)
            stats = images.fetch_missing(self.data, self.account, 'chat', 'title', rows)
            opened.assert_called_once_with('title', rows[0][0]['time'], 'sender')
            closed.assert_called_once_with(backend.return_value, (77, 42))
        self.assertEqual((stats['fetched'], stats['remaining']), (1, 2))
        self.assertEqual(rows[0][1].path.read_bytes(), good)
        self.assertTrue(stats['reason'])

    def test_verified_image_survives_viewer_failure_after_first_picture(self):
        raw = picture()
        rows = [entry(raw, 20, 4), entry(picture('blue'), 10, 5)]
        rows[0][0]['text'] = '（图片）〔V2 缓存，未取得可读图片〕'
        def save(directory, batch, *, on_saved, **unused):
            path = directory / 'a.png'
            path.write_bytes(raw)
            on_saved(dict(timestamp=batch[0], suggested_local_id=4, path=str(path)))
            raise OSError('simulated later error')
        with patch.object(images, 'open_chat_image', return_value=77), patch.object(images, '_Viewer'), \
             patch.object(images, '_close_owned', return_value=True), patch.object(images, 'save_viewer_images', save):
            stats = images.fetch_missing(self.data, self.account, 'chat', 'title', rows)
        self.assertEqual((stats['fetched'], stats['remaining']), (1, 1))
        self.assertEqual(rows[0][0]['text'], '（图片）已校验原图')
        self.assertEqual(self.bind([entry(raw)])['cache_hits'], 1)
        self.assertTrue(stats['reason'])

    def test_real_viewer_saver_and_cache_binder_share_the_callback_contract(self):
        raw = picture()
        rows = [entry(raw, 20, 4)]
        native = Mock()
        native.viewer.return_value = (77, 42)
        native.open_dialog.return_value = (88, True)
        native.name.return_value = (111, '微信图片_20261120205620_4_99.png')
        native.save.side_effect = lambda *_args: _args[-1].write_bytes(raw)
        with patch.object(images, 'open_chat_image', return_value=77), patch.object(images, '_Viewer', return_value=native), \
             patch.object(images, '_close_owned', return_value=True), patch('wechat_viewer_save._Viewer', return_value=native):
            stats = images.fetch_missing(self.data, self.account, 'chat', 'title', rows)
        self.assertEqual((stats['fetched'], stats['remaining'], stats['reason']), (1, 0, ''))
        self.assertEqual(rows[0][1].path.read_bytes(), raw)

    def test_large_requested_range_continues_at_native_batch_boundary(self):
        rows = [entry(picture(), 20, i) for i in range(1, 204)]
        for index, (row, _) in enumerate(rows):
            row['time'] -= index
        sizes = []
        def save(directory, batch, **kwargs):
            self.assertEqual(kwargs['limit'], len(batch))
            self.assertEqual(set(kwargs['expected_local_ids']), set(batch))
            sizes.append(len(batch))
            return {'items': list(batch), 'stop_reason': ''}
        with patch.object(images, 'open_chat_image', return_value=77), patch.object(images, '_Viewer') as backend, \
             patch.object(images, '_close_owned', return_value=True), patch.object(images, 'save_viewer_images', side_effect=save):
            backend.return_value.viewer.return_value = (77, 42)
            images.fetch_missing(self.data, self.account, 'chat', 'title', rows)
            backend.return_value.previous.assert_called_once_with((77, 42))
        self.assertEqual(sizes, [200, 3])

    def test_resume_starts_at_newest_missing_image(self):
        recent = picture()
        (self.source / 'recent.png').write_bytes(recent)
        rows = [entry(picture('blue'), 1, 31), entry(recent, 2, 32)]
        self.bind(rows, self.source)
        with patch.object(images, 'open_chat_image', return_value=77) as opened, \
                patch.object(images, '_Viewer') as native, patch.object(images, '_close_owned', return_value=True), \
                patch.object(images, 'save_viewer_images', return_value={'items': [], 'stop_reason': 'fixture'}) as save:
            native.return_value.viewer.return_value = (77, 42)
            images.fetch_missing(self.data, self.account, 'chat', 'title', rows)
            self.assertEqual(opened.call_args.args[1], rows[0][0]['time'])
            self.assertEqual(list(save.call_args.kwargs['expected_local_ids'].values()), [31])

    def test_concurrent_importers_return_same_usable_file_identity(self):
        raw = picture()
        (self.source / 'a.png').write_bytes(raw)
        def import_one(_):
            rows = [entry(raw)]
            self.bind(rows, self.source)
            return rows[0][1]
        with ThreadPoolExecutor(4) as executor:
            assets = list(executor.map(import_one, range(12)))
        self.assertEqual(len(set(assets)), 1)
        self.assertEqual(copy_media(assets[0], self.base/'export').read_bytes(), raw)

    def test_existing_viewer_and_same_second_do_not_receive_any_commands(self):
        rows = [entry(picture()), entry(picture('blue'), lid=99)]
        with patch.object(images, 'open_chat_image', side_effect=images.HistoryViewError('existing', '已有查看器')) as opened, \
             patch.object(images, '_Viewer'), patch.object(images, '_close_owned') as closed, \
             patch.object(images, 'save_viewer_images') as save:
            self.assertEqual(images.fetch_missing(self.data, self.account, 'chat', 'title', rows)['remaining'], 2)
            opened.assert_not_called()
            stats = images.fetch_missing(self.data, self.account, 'chat', 'title', rows[:1])
            self.assertEqual(stats['reason'], '已有查看器')
            save.assert_not_called()
            closed.assert_not_called()

    def test_replaced_or_modal_viewer_never_closed(self):
        native = Mock()
        native.viewer.return_value = (88, 4)
        self.assertFalse(images._close_owned(native, (88, 3)))
        native.viewer.return_value = (88, 3)
        native.dialog.return_value = 110
        self.assertFalse(images._close_owned(native, (88, 3)))
        native.post.assert_not_called()

    def test_busy_lock_avoids_any_gui(self):
        with patch.object(images, 'OperationLock') as lock, patch.object(images, 'open_chat_image') as opened:
            lock.return_value.acquire.return_value = False
            rows = [entry(picture())]
            self.assertIn('另一个', images.fetch_missing(self.data, self.account, 'chat', 'title', rows)['reason'])
            opened.assert_not_called()
            lock.return_value.release.assert_not_called()
