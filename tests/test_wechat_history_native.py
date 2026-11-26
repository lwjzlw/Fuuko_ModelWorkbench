from datetime import date
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

import wechat_history_native as native
import wechat_history_view as view


class NativeHistoryTests(unittest.TestCase):
    def setUp(self):
        names = ['文件','图片与视频','链接','音乐','小程序','视频号','日期']
        self.tabs = [
            {'name': name, 'id': 'record.record_type_' + ('datetime' if i==6 else f'pagetab_{i}'),
             'rect': [60*i+20,50,38,24]} for i,name in enumerate(names)
        ]
        self.frame = dict(bounds=[0,0,560,500],list=[0,100,560,400],empty=True,tabs=self.tabs,rows=[])
        self.img = Image.new('RGB',(560,500),(250,250,250))
        for t in self.tabs:
            x,y,_,_ = t['rect']
            ImageDraw.Draw(self.img).rectangle((x+9,y+6,x+22,y+15),fill=(48,75,130))
        self.today = date(2026,11,22)

    def test_recall_without_its_own_time_is_reported_separately(self):
        self.frame['rows'] = [{'kind': 'mmui::ChatSystemInfoItemView', 'label': '你撤回了一条消息',
                               'rect': [10,120,300,38]}]
        report = {}
        rows = native.messages(self.frame,560,500,[],self.today,view._time_label,report=report)
        self.assertEqual(rows, [])
        self.assertEqual(report, {'unparsed_native_items': True, 'untimed_recall_seen': True})

    def bitmap(self):
        return bytes(54) + self.img.tobytes('raw','BGRX')

    def test_known_empty_search_and_all_neutral_tabs(self):
        def state():
            return native.controls(self.frame,self.bitmap(),560,500)
        self.assertIs(state(),True)
        self.frame['empty'] = False
        self.assertIs(state(),False)
        self.frame['empty'] = True
        self.tabs[-1]['name'] = '2026-11-20'
        self.assertIsNone(state())
        self.tabs[-1]['name'] = '日期'
        x,y,w,h = self.tabs[3]['rect']
        ImageDraw.Draw(self.img).line((x,y+h-1,x+w-1,y+h-1),fill=(48,75,130))
        self.assertIsNone(state())

    def test_body_and_calendar_date_are_taken_from_the_native_suffix(self):
        self.frame['rows']=[
            {'kind':'mmui::ChatTextItemView','label':'正文里也有 2024年1月2日 09:30\n原文标点！ 2026年11月22日 16:26',
             'rect':[0,105,560,190]},
            {'kind':'mmui::ChatImageItemView','label':'图片 15:20','rect':[0,295,560,205]},
            {'kind':'mmui::ChatTextItemView','label':'过期不可见 2026年11月22日 10:25','rect':[0,520,560,150]},
        ]
        preview=Mock(return_value=(b'PNG',[70,335,87,54]))
        headers={295:{'name':'甲','left':70,'right':530,'top':327,'height':12}}
        rows=native.messages(self.frame,560,500,[],self.today,view._time_label,headers,preview)
        self.assertEqual([(r['time'],r['sender_display']) for r in rows],[('2026-11-22 16:26',None),(None,'甲')])
        self.assertEqual(rows[0]['text'],'正文里也有 2024年1月2日 09:30\n原文标点！')
        self.assertFalse(rows[0]['possibly_cut_off'])
        self.assertEqual(rows[1]['time_label'],'15:20')
        self.assertEqual(rows[1]['preview_png'],b'PNG')
        preview.assert_called_once_with((70,327,530,500),12)

    def test_visible_sender_needs_the_same_native_row_date(self):
        self.frame['rows']=[{'kind':'mmui::ChatTextItemView','label':'原文 2026年11月22日 16:26',
                             'rect':[0,105,560,190]}]
        def text(s,x,y,w,h):
            return {'words':[{'text':s,'bbox':[x,y,w,h]}]}
        def run(clock):
            # Cropped template starts at x=62. Text and date are magnified 3x.
            lines=[text('甲',24,21,48,36),text(clock,1032,21,378,36)]
            return native.sender_headers(self.frame,self.bitmap(),560,500,self.today,view._time_label,
                                         lambda bmp:{'lines':lines},view._positioned_lines)
        self.assertEqual(run('2026年11月22日16:26')[105]['name'],'甲')
        self.assertEqual(run('2026年11月21日16:26'),{})
        self.assertEqual(run('16:26'),{})

    def test_unrecognized_native_provider_preserves_visible_ocr(self):
        self.frame['rows']=[{'kind':'OtherWindow','label':'外部 2026年11月22日 10:25','rect':[0,100,560,190]}]
        ocr=[{'time':'2026-11-22 10:25','bbox':[70,120,300,150]}]
        self.assertEqual(native.messages(self.frame,560,500,ocr,self.today,view._time_label),ocr)

    def test_native_rows_can_be_read_when_system_ocr_is_unavailable(self):
        window = Mock()
        window.capture.return_value = (self.bitmap(),560,500)
        with patch.object(view,'_recognize',side_effect=view.HistoryViewError('wechat_history_ocr','offline')):
            _,frame = view._window_frame(window,4,'合成',native_rows_available=True)
            self.assertEqual(frame['lines'],[])
            self.assertIsNone(frame['ocr_language'])
            with self.assertRaises(view.HistoryViewError):
                view._window_frame(window,4,'合成')
