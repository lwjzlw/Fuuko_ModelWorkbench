import unittest

from wechat_client_text import MAX_TEXT_CHARS, parse_client_text, select_client_messages


class ClientTextTests(unittest.TestCase):
    def test_unicode_multiline_and_copied_order(self):
        original = ("\ufeff发送者甲\r\n2026年11月4日 10:05\r\n  保留缩进\r\n\r\n第二段 😊\r\n"
                    "\r\n发送者乙\r\n2026年11月3日 09:00\r\n收到\r\n")
        rows = parse_client_text(original)
        self.assertEqual(rows[0], {"sender_display": "发送者甲", "time": "2026-11-04 10:05",
                                   "text": "  保留缩进\n\n第二段 😊", "category": "text"})
        self.assertEqual([r["sender_display"] for r in rows], ["发送者甲", "发送者乙"])
        self.assertEqual(select_client_messages(rows), rows[::-1])
        prose = " 甲 \n2026年1月1日 08:00\n活动安排\n\n活动日期\n2026年1月3日 记得带上材料"
        parsed = parse_client_text(prose)[0]
        self.assertEqual(parsed["sender_display"], " 甲 ")
        self.assertTrue(parsed["text"].endswith("2026年1月3日 记得带上材料"))

    def test_minute_filter_is_inclusive_and_ties_keep_real_duplicates(self):
        records = ["甲\n2026年2月3日 00:00\n重复", "乙\n2026年2月3日 00:00\n另一条",
                   "甲\n2026年2月3日 00:00\n重复", "甲\n2026年2月3日 23:59\n结束",
                   "乙\n2026年2月4日 00:00\n隔天"]
        rows = parse_client_text("\n\n".join(records))
        self.assertEqual(select_client_messages(rows, start="2026-02-03", end="2026-02-03"), rows[:4])
        same_minute = select_client_messages(rows, start="2026-02-03 00:00", end="2026-02-03 00:00")
        self.assertEqual([r["text"] for r in same_minute], ["重复", "另一条", "重复"])
        for args in ({"end": "2026-02-03 00:00:00"}, {"start": "2026-02-30"},
                     {"start": "2026-02-04", "end": "2026-02-03"}, {"include": ["bad"]}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                select_client_messages(rows, **args)

    def test_placeholder_categories_preserve_visible_text(self):
        bodies = ["[文件] 年度报告.docx", "[图片]", "[语音] 12秒", "[视频]", "[图片] 只是这句话的开头"]
        rows = parse_client_text("\n\n".join("甲\n2026年2月3日 08:09\n" + body for body in bodies))
        self.assertEqual([r["category"] for r in rows], ["file", "image", "voice", "other", "text"])
        self.assertEqual([r["text"] for r in rows], bodies)
        self.assertEqual(select_client_messages(rows, include=["image", "file"]), rows[:2])

    def test_malformed_or_detectably_cut_record_refuses_whole_block(self):
        first = "甲\n2026年2月3日 08:09\n正文"
        broken = ["", "纯文本", "2026年2月3日 08:09\n缺开头", "甲\n2026年2月3日 08:09\n",
                  first + "\n\n乙\n2026年2月30日 08:09\n不可能的日期",
                  first + "\n\n乙\n2026年2月3日 08:\n截断",
                  first + "\n\n乙\n2026年2月3日 08:09",
                  first + "\n乙\n2026年2月3日 08:09\n缺记录分隔",
                  first + "\n\n2026年2月3日 08:09\n缺发送者",
                  first + "\x00", "x" * (MAX_TEXT_CHARS + 1)]
        for index, text in enumerate(broken):
            with self.subTest(index=index), self.assertRaises(ValueError):
                parse_client_text(text)
