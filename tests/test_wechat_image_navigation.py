"""Synthetic controls and in-memory pixels; never touches a real desktop."""
from ctypes import POINTER, cast, wintypes
from io import BytesIO
import unittest
from unittest.mock import MagicMock, call, patch

from PIL import Image
import wechat_image_navigation as nav


MINUTE = '2026-11-20 20:56'
TITLE = '与“合成”的聊天记录'


def frame():
    image = Image.new('RGB', (120,180), 'white')
    picture = Image.new('RGB', (32,28), (45,130,90))
    image.paste(picture, (20,65))
    buf = BytesIO()
    picture.save(buf, format='PNG')
    rows = [{'time':'2026-11-20 20:57','category':'text','text':'a','bbox':[20,15,90,30]},
            {'time':MINUTE, 'sender_display':'甲','category':'image','text':'[图]','possibly_cut_off':False,
             'bbox':[21,44,89,66], 'preview_bbox':[20,65,32,28], 'preview_png':buf.getvalue()},
            {'time':'2026-11-20 20:55','category':'text','text':'b','bbox':[20,110,90,38]}]
    page = {'hwnd':11,'messages':rows,'width':120,'height':180,'at_top':True,'query_is_empty':True}
    return page, bytes(54) + image.tobytes('raw','BGRX')


class ImageOpenTests(unittest.TestCase):
    def test_same_child_gets_standard_double_click_or_only_the_opening_click(self):
        backend = object.__new__(nav._ImageClick)
        backend.history = (11, TITLE)
        backend._ready = MagicMock()
        backend.ancestor = lambda target, kind: 11 if target == 15 and kind == 2 else 0
        for opened in (False, True):
            with self.subTest(opened=opened), patch.object(nav.navigation._Navigate, 'message') as send, \
                 patch.object(nav, '_viewers', return_value={22} if opened else set()):
                backend.message(15, 0x201, 1, 123)
                backend.message(15, 0x202, 0, 123)
                actions = [call(15,0x201,1,123), call(15,0x202,0,123)]
                if not opened:
                    actions += [call(15,0x203,1,123), call(15,0x202,0,123)]
                self.assertEqual(send.call_args_list, actions)

    def test_requires_minute_boundaries_and_unique_image_with_sender(self):
        page, _ = frame()
        self.assertIs(nav._candidate(page,MINUTE,'甲'), page['messages'][1])
        self.assertIsNone(nav._candidate({**page,'at_top':False,'messages':page['messages'][1:]},MINUTE,'甲'))
        self.assertIsNone(nav._candidate({**page,'messages':page['messages'][:-1]},MINUTE,'甲'))
        duplicate = {**page['messages'][1], 'sender_display':'乙'}
        page['messages'].insert(2,duplicate)
        with self.assertRaises(nav.view.HistoryViewError):
            nav._candidate(page,MINUTE,None)
        self.assertIs(nav._candidate(page,MINUTE,'乙'),duplicate)
        page['messages'][2]['sender_display'] = None
        with self.assertRaises(nav.view.HistoryViewError):
            nav._candidate(page,MINUTE,'甲')

    def test_crop_requires_same_pixels_inside_row(self):
        page, bmp = frame()
        backend = MagicMock()
        backend.capture.return_value = (bmp,120,180)
        row = page['messages'][1]
        self.assertEqual(nav._checked_point(backend,11,TITLE,page,row),(36,79))
        corrupt = bytearray(bmp)
        corrupt[54+4*(75*120+30)] ^= 255
        backend.capture.return_value = (bytes(corrupt),120,180)
        with self.assertRaises(nav.view.HistoryViewError):
            nav._checked_point(backend,11,TITLE,page,row)
        with self.assertRaises(nav.view.HistoryViewError):
            nav._checked_point(backend,11,TITLE,page,{**row,'preview_bbox':[20,30,32,28]})

    def test_separate_card_title_blocks_double_click_while_embedded_pixels_do_not(self):
        page,_ = frame()
        header = {'bbox':[21,44,12,14],'text':'甲'}
        embedded = {'bbox':[22,72,25,13],'text':'图内印字'}
        page['lines'] = [header, embedded]
        self.assertIs(nav._candidate(page,MINUTE,'甲'),page['messages'][1])
        page['lines'].append({'bbox':[21,97,75,12],'text':'网页链接'})
        with self.assertRaises(nav.view.HistoryViewError):
            nav._candidate(page,MINUTE,'甲')

    def test_preexisting_viewer_not_touched(self):
        with patch.object(nav,'_ImageClick'), patch.object(nav,'_viewers',return_value={33}), \
             patch.object(nav.navigation,'ensure_history_window') as locate:
            with self.assertRaises(nav.view.HistoryViewError):
                nav.open_chat_image('合成',MINUTE,'甲')
            locate.assert_not_called()

    def test_separate_centered_sender_recall_can_follow_the_image(self):
        page,_ = frame()
        for label, position, accept in [
            ('"甲" 撤回 了一条消息', [38,101,44,7], True),
            ('“甲”撤回了一条消息', [38,101,44,7], True),
            ('“乙”撤回了一条消息', [38,101,44,7], False),
            ('“甲”撤回了一条消息 重新编辑', [38,101,44,7], False),
            ('“甲”撤回了一条消息', [23,101,44,7], False),
            ('“甲”撤回了一条消息', [38,95,44,7], False),
            ('网页链接', [38,101,44,7], False),
        ]:
            with self.subTest(label=label, position=position):
                page['lines'] = [{'text':label, 'bbox':position}]
                if accept:
                    self.assertIs(nav._candidate(page,MINUTE,'甲'),page['messages'][1])
                else:
                    with self.assertRaises(nav.view.HistoryViewError):
                        nav._candidate(page,MINUTE,'甲')

    def test_verified_new_viewer_and_ownership(self):
        page, bmp = frame()
        for owner, success in ((30,True),(31,False)):
            with self.subTest(owner=owner), patch.object(nav,'_ImageClick') as ctor, \
                 patch.object(nav.navigation,'ensure_history_window',return_value={'hwnd':11,'title':TITLE}), \
                 patch.object(nav,'_viewers',side_effect=[set(),set(),{22}]), \
                 patch.object(nav.view,'read_history_window',return_value=page), \
                 patch.object(nav.navigation,'scroll_history') as scroll:
                backend = ctor.return_value
                def pid(hwnd, dest):
                    cast(dest, POINTER(wintypes.DWORD)).contents.value = 30 if hwnd==11 else owner
                    return 1
                backend.process_id.side_effect = pid
                backend.target.return_value = (11,TITLE)
                backend.capture.return_value = (bmp,120,180)
                if success:
                    self.assertEqual(nav.open_chat_image('合成',MINUTE,'甲'),22)
                else:
                    with self.assertRaises(nav.view.HistoryViewError):
                        nav.open_chat_image('合成',MINUTE,'甲')
                scroll.assert_not_called()
                backend.click_bubble.assert_called_once_with(11,TITLE,(36,79),(120,180))

    def test_wrong_or_filtered_target_prevents_any_click(self):
        page,_ = frame()
        for change in ({'hwnd':77},{'query_is_empty':False}):
            with self.subTest(change=change), patch.object(nav,'_ImageClick') as ctor, \
                 patch.object(nav,'_viewers',return_value=set()), \
                 patch.object(nav.navigation,'ensure_history_window',return_value={'hwnd':11,'title':TITLE}), \
                 patch.object(nav.view,'read_history_window',return_value={**page,**change}):
                with self.assertRaises(nav.view.HistoryViewError):
                    nav.open_chat_image('合成',MINUTE,'甲')
                ctor.return_value.click_bubble.assert_not_called()
