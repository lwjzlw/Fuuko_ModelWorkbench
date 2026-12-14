"""Task routes only for loaded/available packs and discovered builtin skills."""
import copy
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from toolbox import Toolbox, TOOLBOX_SCHEMAS
from skill_library import SkillLibrary

class ToolTaskRoutingTests(unittest.TestCase):
    def box(self, packs, mode='full'):
        box=Toolbox.__new__(Toolbox)
        box.native=SimpleNamespace(mode=mode)
        box.packs={p:dict(id=p,name=p,enabled=True,available=True,tools=['fixture']) for p in packs}
        box.entries={n:('fixture',{}) for n in ('skill_list','skill_read','dsh_catalog','dsh_describe')}
        return box

    def test_small_routes_and_stable_prefix_without_schemas_or_bodies(self):
        box=self.box(['skills','preview','office','office_write','document','spreadsheet','dsh','session'])
        skills=SimpleNamespace(available_builtin=lambda names:{'builtin:'+n for n in names})
        before=copy.deepcopy(TOOLBOX_SCHEMAS)
        with patch.object(SkillLibrary,'for_native',return_value=skills) as discover:
            text=box.directory(); self.assertEqual(text,box.directory()); self.assertEqual(discover.call_count,1)
        route=text.splitlines()[1]
        self.assertLessEqual(len(route),350)
        for target in ('code-change-and-test','frontend-design/web-preview-loop','preview','office_write','document','spreadsheet','dsh_catalog/describe','session（仍须授权范围）'):
            self.assertIn(target,route)
        self.assertNotIn('parameters',text); self.assertEqual(before,TOOLBOX_SCHEMAS)
        box.packs['session']['enabled']=False
        self.assertEqual(box.directory(),text)  # per-task stable, calls still recheck switches

    def test_disabled_unavailable_unloaded_and_missing_skills_not_recommended(self):
        for field,value in [('enabled',False),('available',False),('tools',[])]:
            box=self.box(['skills','preview','dsh','session'])
            for pack in box.packs.values(): pack[field]=value
            with patch.object(SkillLibrary,'for_native',side_effect=AssertionError('must not discover')):
                self.assertEqual(box.directory(),'')
        box=self.box(['skills','document'])
        with patch.object(SkillLibrary,'for_native',return_value=SimpleNamespace(available_builtin=lambda names:set())):
            text=box.directory()
        self.assertNotIn('code-change',text); self.assertNotIn('前端',text); self.assertIn('PDF/文档→document',text)

    def test_read_mode_does_not_recommend_code_writes_and_discovery_failure_is_safe(self):
        box=self.box(['skills'],mode='read')
        with patch.object(SkillLibrary,'for_native',return_value=SimpleNamespace(available_builtin=lambda names:{'builtin:code-change-and-test'})):
            self.assertNotIn('code-change-and-test',box.directory())
        box=self.box(['skills','preview'])
        with patch.object(SkillLibrary,'for_native',side_effect=OSError('fixture')):
            self.assertIn('前端→preview',box.directory())

if __name__=='__main__': unittest.main()
