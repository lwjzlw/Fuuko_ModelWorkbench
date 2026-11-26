import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw, ImageOps

import wechat_viewer_save as save


A = '20261120205636'
B = '20261120205410'


class NativeFixture:
    def __init__(self, names, *, existing=False, broken=False):
        self.names = names
        self.index = 0
        self.existing = existing
        self.broken = broken
        self.saved = []
        self.cancelled = []

    def viewer(self, expected):
        if expected not in (None, 23):
            raise save._error('wrong viewer')
        return (23, 10)

    def previous(self, viewer):
        self.index += 1

    def open_dialog(self, viewer):
        return self.index + 30, not (self.existing and self.index == 0)

    def name(self, viewer, dialog):
        name = self.names[self.index]
        if not save.DEFAULT_NAME.fullmatch(name):
            raise save._error('unrecognized name')
        return 11, name

    def save(self, viewer, dialog, edit, name, staged):
        self.saved.append(staged)
        if self.broken:
            staged.write_bytes(b'not a picture')
        else:
            Image.new('RGB', (13, 7), (29, 119, 211)).save(staged, format='PNG')

    def cancel(self, viewer, dialog):
        self.cancelled.append(dialog)


class ViewerSaveTests(unittest.TestCase):
    @staticmethod
    def toolbar(*, offset=0):
        strip = Image.new('L', (1200,64), 230)
        for x,y,width,height,pattern in [(450,19,22,22,save._TRANSLATE), (510,16,20,25,save._DOWNLOAD)]:
            icon = Image.frombytes('L', (16,19), bytes(60 if p == '#' else 230 for p in ''.join(pattern)))
            strip.paste(icon.resize((width,height), Image.Resampling.NEAREST), (x+offset,y))
        draw = ImageDraw.Draw(strip)
        for x in (697,706,715):
            draw.ellipse((x+offset, 28, x+offset+3, 31), fill=60)
        return strip

    def test_toolbar_identifies_download_with_two_distinct_adjacent_controls(self):
        bar = self.toolbar()
        point = save._toolbar_download(bar,1.5)
        self.assertEqual(point, (520,28))
        self.assertEqual(save._toolbar_download(ImageOps.invert(bar),1.5), point)
        self.assertEqual(save._toolbar_download(self.toolbar(offset=102),1.5), (622,28))
        more_missing = bar.copy()
        ImageDraw.Draw(more_missing).rectangle((680,10,740,45),fill=230)
        self.assertIsNone(save._toolbar_download(more_missing,1.5))
        translate_missing = bar.copy()
        ImageDraw.Draw(translate_missing).rectangle((440,10,480,45),fill=230)
        self.assertIsNone(save._toolbar_download(translate_missing,1.5))
        double = bar.copy()
        double.paste(bar.crop((440,0,735,64)), (820,0))
        self.assertIsNone(save._toolbar_download(double,1.5))

    def test_96dpi_client_uses_its_native_hinting_and_all_three_icons(self):
        strip = Image.new('L',(850,64),230)
        translate = """
        .####......####. #####......##### ##............## ##............##
        ##.....#......## ....########.... .....##..##..... ......#..#......
        .......###...... .......##....... ......##.##..... ##..##....##..##
        ##............## ##............## #####......##### .####......####.
        """.split()
        download = """
        ......##...... ......##...... ......##...... .####.##.####.
        ##....##....## ##....##....## ##....##....## ##....##....##
        ##..#.##.#..## ##..######..## ##...####...## ##....##....##
        ##..........## ##..........## ##..........## ############## ..##########..
        """.split()
        more = ['##....##....##']*2
        for position,rows in [((470,12),translate), ((511,11),download), ((660,19),more)]:
            glyph = Image.frombytes('L',(len(rows[0]),len(rows)),bytes(70 if c=='#' else 230 for c in ''.join(rows)))
            strip.paste(glyph,position)
        self.assertEqual(save._toolbar_download(strip,1.0),(518,19))
        for width in (856,1280):
            wider = Image.new('L',(width,64),230)
            wider.paste(strip.crop((0,0,640,64)),(0,0))
            wider.paste(strip.crop((640,0,850,64)),(width-210,0))
            self.assertEqual(save._toolbar_download(wider,1.0),(518,19))
        distorted = strip.copy()
        ImageDraw.Draw(distorted).rectangle((666,19,669,20),fill=230)
        ImageDraw.Draw(distorted).rectangle((663,19,664,20),fill=70)
        self.assertIsNone(save._toolbar_download(distorted,1.0))
        ImageDraw.Draw(strip).rectangle((470,12,485,27),fill=70)
        self.assertIsNone(save._toolbar_download(strip,1.0))

    def test_new_viewer_waits_for_toolbars_first_paint_then_clicks_once(self):
        view = object.__new__(save._Viewer)
        viewer = (23,101)
        size = (1200,750)
        blank = (Image.new('L',(1200,64),230), size)
        ready = (self.toolbar(), size)
        view.dialog = Mock(side_effect=[None,None,91])
        view._ready_for_key = Mock(return_value=True)
        view.get_dpi = Mock(return_value=144)
        view.toolbar_strip = Mock(side_effect=[blank,blank,ready,ready])
        view._viewer_key = Mock(side_effect=AssertionError('unexpected shortcut'))
        with patch.object(save.time, 'sleep') as sleep, patch('wechat_history_navigation._Navigate') as nav:
            self.assertEqual(view.open_dialog(viewer), (91,True))
            self.assertEqual(sleep.call_count, 2)
            nav.return_value.event.assert_called_once_with(23,save.VIEWER,(520,28),expected_size=size)

    def test_missing_toolbar_times_out_without_click(self):
        view = object.__new__(save._Viewer)
        view.dialog = Mock(return_value=None)
        view._ready_for_key = Mock(return_value=True)
        view.get_dpi = Mock(return_value=144)
        view.toolbar_strip = Mock(return_value=(Image.new('L',(1200,64),230),(1200,750)))
        view._viewer_key = Mock(side_effect=save._error('shortcut fallback'))
        with patch.object(save.time,'sleep'), patch.object(save.time,'monotonic',side_effect=[0.,.3,.6,1.,1.3]), \
                patch('wechat_history_navigation._Navigate') as nav:
            with self.assertRaisesRegex(save.HistoryViewError,'shortcut fallback'):
                view.open_dialog((23,101))
            self.assertEqual(view.toolbar_strip.call_count,4)
            nav.return_value.event.assert_not_called()

    def test_saved_callback_sees_verified_file_before_next_item(self):
        native = NativeFixture([f'微信图片_{A}.png', f'微信图片_{B}.png'])
        indexes = []
        def observe(record):
            indexes.append((record['timestamp'],native.index,Path(record['path']).is_file()))
            if native.index == 1:
                raise OSError('cache write failed')
        with tempfile.TemporaryDirectory() as temp, patch.object(save,'_Viewer',return_value=native):
            result = save.save_viewer_images(temp, [A,B], limit=2, on_saved=observe)
            self.assertEqual(indexes,[(A,0,True),(B,1,True)])
            self.assertEqual(len(result['items']),2)
            self.assertIn('cache write failed',result['stop_reason'])

    def test_exact_allowed_timestamps_owned_dialogs_and_image_bytes(self):
        names = [f'微信图片_{A}_574_89.png', f'微信图片_{B}_399_10.jpeg']
        target = NativeFixture(names, existing=True)
        with tempfile.TemporaryDirectory() as temp, patch.object(save, '_Viewer', return_value=target):
            folder = Path(temp)
            result = save.save_viewer_images(folder, {A,B}, expected_viewer=23,
                                             expected_local_ids={A:574,B:399}, limit=2)
            self.assertEqual([r['timestamp'] for r in result['items']], [A,B])
            self.assertEqual([r['suggested_local_id'] for r in result['items']], [574,399])
            paths = []
            for row in result['items']:
                path = Path(row['path'])
                self.assertEqual((path.parent, path.suffix), (folder, '.png'))
                self.assertEqual((row['width'], row['height']), (13,7))
                self.assertEqual(row['md5'], hashlib.md5(path.read_bytes()).hexdigest())
                self.assertEqual(row['sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
                paths.append(path)
            self.assertEqual(set(folder.iterdir()), set(paths))
            self.assertEqual(len(set(paths)), 2)
            self.assertFalse(target.cancelled)

    def test_unwanted_or_repeated_item_stops_and_preserves_existing_dialog(self):
        with tempfile.TemporaryDirectory() as temp:
            existing = NativeFixture([f'微信图片_{B}.png'], existing=True)
            with patch.object(save, '_Viewer', return_value=existing):
                self.assertEqual(save.save_viewer_images(temp, [A])['items'], [])
            self.assertFalse(existing.cancelled)
            self.assertFalse(existing.saved)
            repeated = NativeFixture([f'微信图片_{A}.png']*2)
            with patch.object(save, '_Viewer', return_value=repeated):
                rows = save.save_viewer_images(temp, [A,B], limit=2)['items']
            self.assertEqual(len(rows), 1)
            self.assertIsNone(rows[0]['suggested_local_id'])
            self.assertEqual(repeated.cancelled, [31])

    def test_id_mismatch_and_nonimage_never_publish(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            for name in (f'微信图片_{A}_900_2.png', f'微信图片_{A}.png', 'user-edited.jpg'):
                target = NativeFixture([name])
                with patch.object(save, '_Viewer', return_value=target):
                    result = save.save_viewer_images(folder, [A], expected_local_ids={A:899})
                self.assertFalse(result['items'])
                self.assertEqual(target.cancelled, [30])
                self.assertFalse(target.saved)
            target = NativeFixture([f'微信图片_{A}.png'], broken=True)
            with patch.object(save, '_Viewer', return_value=target):
                self.assertFalse(save.save_viewer_images(folder, [A])['items'])
            self.assertFalse(list(folder.iterdir()))

    def test_dialog_selection_requires_viewer_owner_same_process_and_dialog_class(self):
        view = object.__new__(save._Viewer)
        view.viewer = Mock(return_value=(10,101))
        view._windows = lambda title: [31,32,33,34] if title == '保存' else []
        view._pid = lambda h: 404 if h == 31 else 101
        view._owned = lambda h,viewer: h in [31,32,34] and viewer == 10
        view._class = lambda h: 'edit' if h == 32 else '#32770'
        self.assertEqual(view.dialog((10,101)), 34)
        view._class = lambda h:'#32770'
        with self.assertRaises(save.HistoryViewError):
            view.dialog((10,101))

    def test_confusing_or_out_of_scope_input_does_not_touch_windows(self):
        with patch.object(save,'_Viewer',side_effect=AssertionError('invalid before UI')):
            for stamps,limit in ((A,1),([],1),([A],0),(['20261390205636'],1)):
                with self.assertRaises(ValueError):
                    save.save_viewer_images('.',stamps,limit=limit)

    def test_keys_only_use_ready_viewer_or_its_verified_owner_after_own_save(self):
        view = object.__new__(save._Viewer)
        viewer = (23, 101)
        view.saved_viewer = None
        view.bound_viewer = None
        view.expected_history = None
        view.dialog = lambda identity: None
        view.enabled = lambda h:True
        view.foreground = lambda:71
        view._pid = lambda h:101 if h in (23,71) else 700
        view._owned = lambda h, owner:h == 23 and owner == 71
        self.assertFalse(view._ready_for_key(viewer))
        view.saved_viewer = viewer
        self.assertTrue(view._ready_for_key(viewer))
        view.foreground = lambda:56
        self.assertFalse(view._ready_for_key(viewer))
        view.bound_viewer = viewer
        self.assertTrue(view._ready_for_key(viewer))
        view.foreground = lambda:23
        self.assertTrue(view._ready_for_key(viewer))
        view.dialog = lambda identity:45
        self.assertFalse(view._ready_for_key(viewer))
