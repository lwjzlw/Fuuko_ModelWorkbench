"""Validation, stale answers and preview boundaries. No user data."""
from pathlib import Path
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: F401
import question_cards as cards
import run_journal
from server import Workbench
from worker import Inbox


class QuestionCards(unittest.TestCase):
    def test_answer_shapes(self):
        q = dict(options=['A, B', 'C'], multi_select=True)
        text, d = cards.answer(q, dict(selections=['A, B', 'C'], custom='  Foo, Bar  '))
        self.assertEqual(text,'A, B, C, Foo, Bar')
        self.assertEqual(d['selections'],q['options'])
        self.assertEqual(d['custom'],'Foo, Bar')
        for changes, body in [
                ({},dict(skipped=True)), ({},dict(selections=[])), ({},dict(custom=' ')),
                ({},dict(selections=['A','B'])), ({},dict(selections=['C','C'])),
                (dict(multi_select=False),dict(selections=['C'],custom='X')),
                (dict(multi_select=False),dict(selections=['A, B','C'])),
                (dict(allow_custom=False),dict(custom='C')), (dict(allow_custom=False),dict(text='other')),
                (dict(required=False),dict(skipped=True,custom='X')),
                (dict(interaction_kind='permission'),dict(selections=['C'])),
                ({},dict(custom='a'*20001)), ({}, dict(custom='X\0Y'))]:
            with self.subTest(changes=changes,fields=list(body)), self.assertRaises(ValueError):
                cards.answer({**q,**changes},body)

    def test_skip_and_structured_ledger_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            inbox=Inbox(dict(run_id='a'*32,data_dir=d,interactive=True))
            inbox.path.mkdir(parents=True)
            for index, body in enumerate([dict(skipped=True),dict(selections=['x,y','z'],custom='q')]):
                text,detail=cards.answer(dict(options=['x,y','z'],required=False,multi_select=True),body)
                row=dict(kind='answer',id=str(index),question_id='q'+str(index),text=text,**detail)
                (inbox.path/(str(index)+'.json')).write_text(json.dumps(row),encoding='utf8')
            items=inbox.take()
            self.assertEqual(len(items),2)
            self.assertTrue(items[0]['skipped'])
            self.assertEqual(items[0]['text'],'')
            self.assertEqual(items[1]['selections'],['x,y','z'])
            self.assertFalse(inbox.take())
            restored=run_journal.restore_inputs(inbox.path,inbox.path/'journal')
            for old,new in zip(items,restored,strict=True):
                self.assertEqual({k:new[k] for k in old},old)

    def test_relative_absolute_and_per_option_paths(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'project'
            root.mkdir()
            for name in ('a.png','图 1.png','book.pdf','danger.cmd','.env.txt','private.md'):
                (root/name).write_bytes(b'fixture')
            (root.parent/'x.png').write_bytes(b'outside')
            args=cards.bind_files(dict(question='请核对 [文件](book.pdf)。',options=['A','B'],
                                     option_details=[dict(preview='图 1.png'),dict(description='选择 a.png')],
                                     attachments=['../x.png','//server/share/x.png',str(root/'a.png'),'.env.txt','danger.cmd'],
                                     question_files=[{'path':'private.md'}]),root,Workbench.clean_reference)
            self.assertEqual({(r['path'],r.get('option_index')) for r in args['question_files']},
                             {('book.pdf',None),('图 1.png',0),('a.png',1),('a.png',None)})
            self.assertNotIn('question_files',cards.bind_files({**args,'interaction_kind':'permission'},root,Workbench.clean_reference))
            self.assertIsNone(cards.checked_file(root,str(root.parent/'x.png')))
            self.assertIsNone(cards.checked_file(root,'a.png:stream.png'))
            os.link(root.parent/'x.png', root/'alias.png')
            self.assertIsNone(cards.checked_file(root,'alias.png'))


if __name__ == '__main__':
    unittest.main()
