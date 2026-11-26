import unittest
from datetime import date
from io import BytesIO
from unittest.mock import Mock

import wechat_history_view as view
from wechat_history_preview import picture_preview


def row(text, x, y, width=100, height=16):
    return {'text': text, 'bbox': [x, y, width, height]}


class Canvas:
    def __init__(self, width, height):
        self.width, self.height = width, height
        self.bmp = bytearray(54) + bytearray(bytes((250,250,250,255)) * (width*height))

    def box(self, x1, y1, x2, y2, shade):
        pattern = bytes((shade,shade,shade,255))*(x2-x1)
        for y in range(y1,y2):
            start = 54 + 4*(self.width*y + x1)
            self.bmp[start:start+len(pattern)] = pattern

    def header(self, label='0 搜 索'):
        self.box(44,33,436,35,223)
        self.box(44,66,436,68,223)
        self.box(55,43,66,54,162)
        self.box(71,43,91,54,161)
        tabs = [row('文件',45,90,25,12),row('图片',99,90,26,12),row('日期',155,90,28,12)]
        for tab in tabs:
            x,y,w,h = tab['bbox']
            self.box(x,y,x+w,y+h,88)
        self.box(0,116,self.width,118,239)
        return [row(label,55,43,38,12)]+tabs


class HistoryViewTests(unittest.TestCase):
    def test_single_complete_short_text_with_blank_space_below(self):
        page = Canvas(600, 440)
        lines = [row('甲', 50, 150), row('昨天 09:20', 435, 150), row('短消息', 50, 185)]
        def visible():
            return view._messages(lines,600,440,today=date.today(),thumbnail=lambda *_:False,
                                  blank_tail=lambda *args:view._blank_below_text(page.bmp,600,440,*args))[0]
        self.assertFalse(visible()['possibly_cut_off'])
        page.box(55,360,130,372,50)
        self.assertTrue(visible()['possibly_cut_off'])

    def test_only_unique_exact_title_supported(self):
        windows = object.__new__(view._Windows)
        records = {'与"Case"的聊天记录': [10, 11], '与“Case”的聊天记录': [12]}

        def find(_, after, __, title):
            entries = records.get(title, [])
            i = entries.index(after) + 1 if after else 0
            return entries[i] if i < len(entries) else 0

        windows.find = find
        windows.matches = Mock(side_effect=lambda hwnd, title: hwnd == 11)
        self.assertEqual(windows.target('Case'), (11, '与"Case"的聊天记录'))
        windows.matches = Mock(return_value=True)
        with self.assertRaises(view.HistoryViewError) as invalid:
            windows.target('Cas')
        self.assertEqual(invalid.exception.code, 'wechat_history_not_open')
        with self.assertRaises(view.HistoryViewError) as duplicate:
            windows.target('Case')
        self.assertEqual(duplicate.exception.code, 'wechat_history_ambiguous')

    def test_minute_precision_and_undated_clock(self):
        today = date(2026, 1, 1)
        self.assertEqual(view._time_label('2025 年 9 月 8 日 13 : 06', today)[0], '2025-09-08 13:06')
        self.assertEqual(view._time_label('2025 年 9 月 8 日 1 3 ： 06', today)[0], '2025-09-08 13:06')
        self.assertEqual(view._time_label('2025/9/8 13:06:27', today)[0], '2025-09-08 13:06')
        self.assertEqual(view._time_label('昨 天 08 ： 35', today)[0], '2025-12-31 08:35')
        self.assertEqual(view._time_label('昨天 下午 3:41', today)[0], '2025-12-31 15:41')
        self.assertEqual(view._time_label('13：06', today), (None, '13:06'))
        self.assertIsNone(view._time_label('2026年2月30日18:00', today))

    def test_message_file_thumbnail_and_partial_are_separated(self):
        lines = [
            row('2026年1月1日13:06', 601, 200), row('甲', 105, 200),
            row('看 下 午 的 文 件', 105, 235),
            row('2026年1月1日13:06', 601, 300), row('乙', 105, 301),
            row('文 件 .pdf', 121, 330), row('315 KB', 121, 368),
            row('2026年1月1日13:07', 601, 400), row('甲', 105, 400),
            row('2026年1月1日13:08', 601, 590), row('乙', 105, 590),
        ]
        parsed = view._messages(lines, 840, 610, today=date(2026, 1, 1), thumbnail=lambda box, unit: box[1] == 416)
        self.assertEqual([entry['category'] for entry in parsed], ['text', 'file', 'image', 'other'])
        self.assertEqual([entry['sender_display'] for entry in parsed], ['甲','乙','甲','乙'])
        self.assertEqual(parsed[0]['text'], '看下午的文件')
        self.assertTrue(parsed[-1]['possibly_cut_off'])
        self.assertFalse(any(entry['possibly_cut_off'] for entry in parsed[:-1]))

    def test_merged_columns_preserve_word_coordinates(self):
        words = [row('甲', 105, 200, 15), row('2026年1月1日', 600, 202, 100), row('13:06', 708, 201, 50)]
        lines = view._positioned_lines([{'text': '', 'words': words}], 840)
        self.assertEqual([line['text'] for line in lines], ['甲', '2026年1月1日 13:06'])
        self.assertEqual(lines[1]['bbox'], [600,201,158,17])
        self.assertEqual(lines[1]['words'][1]['bbox'], [708,201,50,16])

    def test_link_filename_in_body_alone_is_not_a_file_card(self):
        self.assertEqual(view._category([row('please read notes.pdf', 0, 0)], False)[0], 'text')
        self.assertEqual(view._category([row('[ 图 片 ]', 0, 0)], False)[0], 'image')

    def test_thumbnail_requires_a_substantial_textured_region(self):
        width, height = 210, 120
        bmp = bytearray(b'\0' * 54 + b'\xff' * (4 * width * height))
        full = (0, 0, width, height)
        self.assertFalse(view._thumbnail_signal(bmp, width, height, full, 1))
        for y in range(70):
            for x in range(70):
                i = 54 + (y * width + x) * 4
                bmp[i:i+3] = bytes(((x * 7) % 256, (y * 7) % 256, (x + y) % 256))
        self.assertTrue(view._thumbnail_signal(bmp, width, height, full, 1))
        self.assertFalse(view._thumbnail_signal(bmp, width, height, (0, 0, 28, 28), 1))

    def test_white_document_preview_and_centered_notice(self):
        page = Canvas(960,600)
        page.box(170,246,441,366,255)
        # Sparse dark "print" in a document screenshot, on a white panel.
        for y in (262,275,340):
            page.box(180,y,310,y+2,50)
        rows = [row('甲',170,210,20),row('2026年1月2日13:40',578,210,150),
                row('embedded text',175,260,136,8),row('撤回了一条消息',425,388,130),
                row('侧栏',790,278,55),row('乙',170,460,20),row('2026年1月2日13:39',578,460,150)]
        result = view._messages(rows,960,600,today=date.today(),
                                thumbnail=lambda box,u:view._thumbnail_signal(page.bmp,960,600,box,u))
        self.assertEqual(result[0]['category'], 'image')
        self.assertNotIn('embedded text', result[0]['text'])
        self.assertEqual(result[0]['image_ocr_text'], 'embedded text')

    def test_opt_in_preview_contains_only_the_document_panel(self):
        from PIL import Image
        page = Canvas(610, 450)
        page.box(76, 148, 111, 161, 15)   # sender's header
        page.box(75, 179, 266, 301, 255)  # the displayed document screenshot
        page.box(88, 207, 240, 211, 72)
        page.box(40, 340, 250, 350, 91)   # another record
        lines = [row('甲',76,146,30), row('昨天 11:10',450,146,65),
                 row('文档内的字',88,207,100), row('乙',76,338,30), row('昨天 11:08',450,338,65)]
        parse = dict(today=date.today(), thumbnail=lambda box,u:view._thumbnail_signal(page.bmp,610,450,box,u))
        plain = view._messages(lines,610,450,**parse)
        self.assertNotIn('preview_png', plain[0])
        with_pic = view._messages(lines,610,450,**parse,
                                  preview=lambda box,h:picture_preview(page.bmp,610,450,box,h))
        image = with_pic[0]
        self.assertEqual((image['preview_bbox'], image['presentation']), ([75,179,191,122],'微信客户端显示预览'))
        with Image.open(BytesIO(image['preview_png'])) as crop:
            self.assertEqual((crop.format, crop.size), ('PNG', (191,122)))
            self.assertEqual(set(crop.convert('L').tobytes()), {72,255})
        self.assertNotIn('preview_png', with_pic[1])

    def test_preview_rejects_clipped_panel_and_unidentified_sender(self):
        page = Canvas(620,400)
        page.box(80,169,270,396,255)
        self.assertIsNone(picture_preview(page.bmp,620,400,(80,150,580,385),16))
        lines = [row('昨天 10:00',460,130,80), row('乙',80,350,30), row('昨天 09:00',460,350,80)]
        preview = Mock(side_effect=AssertionError('no matching sender'))
        rows = view._messages(lines,620,400,today=date.today(),thumbnail=lambda box,u:box[1]==146,preview=preview)
        self.assertNotIn('preview_png', rows[0])
        preview.assert_not_called()

    def test_sparse_text_and_adjacent_border_are_not_exported_as_a_picture(self):
        page = Canvas(530,310)
        for y in range(80,210,18):
            for x in range(67,205,9):
                page.box(x, y, x+3, y+8, 73)
        self.assertIsNone(picture_preview(page.bmp,530,310,(65,61,490,235),16))
        page.box(61,74,251,215,255)
        page.box(55,90,61,200,100)  # panel extends into the left guard
        self.assertIsNone(picture_preview(page.bmp,530,310,(65,61,490,235),16))

    def test_scroll_position_needs_track_start_and_visible_thumb(self):
        page = Canvas(480,390); lines = page.header()
        def state():
            return view._page_controls(page.bmp,480,390,lines)['at_top']
        self.assertIsNone(state())
        page.box(472,120,477,176,182)
        self.assertTrue(state())
        page.box(472,120,477,176,250)
        page.box(472,160,477,216,182)
        self.assertFalse(state())
        page.box(0,116,480,118,250)
        self.assertIsNone(state())

    def test_search_box_placeholder_only_and_selection_state(self):
        page = Canvas(480,390); lines = page.header()
        def empty():
            return view._page_controls(page.bmp,480,390,lines)['query_is_empty']
        self.assertTrue(empty())  # Normal 文件、图片、日期 actions below the input.
        lines[0]['text'] = '文件:PDF'
        self.assertFalse(empty())
        lines[0]['text'] = '搜索'
        page.box(71,43,91,54,27)  # A dark, typed word can match the placeholder string.
        self.assertIsNone(empty())
        page.box(71,43,91,54,161)
        page.box(155,104,183,106,85)  # Possible selected tab.
        self.assertIsNone(empty())

    def test_no_search_text_needs_recognizable_magnifying_glass(self):
        page = Canvas(480,390); lines = page.header()
        del lines[0]
        page.box(54,41,94,56,250)
        self.assertIsNone(view._page_controls(page.bmp,480,390,lines)['query_is_empty'])
        # A ring with a hole and a diagonal trailing handle.
        for y in range(12):
            for x in range(12):
                dist = (x-4)**2+(y-4)**2
                if 9 <= dist <= 20 or (x == y and x >= 7):
                    page.box(55+x,42+y,56+x,43+y,163)
        self.assertTrue(view._page_controls(page.bmp,480,390,lines)['query_is_empty'])
        page.box(58,45,62,49,163)
        self.assertIsNone(view._page_controls(page.bmp,480,390,lines)['query_is_empty'])


if __name__ == '__main__':
    unittest.main()
