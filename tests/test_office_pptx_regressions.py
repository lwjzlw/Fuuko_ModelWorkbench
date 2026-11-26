"""PPTX content and relationship regressions using synthetic files and the real worker."""
from pathlib import Path
import unittest
import zipfile

from tests import test_plugin_office as fixture
from native_tools import ToolError

try:
    from lxml import etree
    from pptx import Presentation
    from pptx.enum.action import PP_ACTION
    from pptx.enum.shapes import PP_PLACEHOLDER
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    from pptx.util import Inches
    _HAS_PPTX = True
except ImportError:
    _HAS_PPTX = False


P = 'http://schemas.openxmlformats.org/presentationml/2006/main'
A = 'http://schemas.openxmlformats.org/drawingml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
P14 = 'http://schemas.microsoft.com/office/powerpoint/2010/main'


@unittest.skipUnless(_HAS_PPTX and fixture.plugin_office.available(None), 'vendor/office 未安装')
class OfficePptxRegressions(unittest.TestCase):
    setUp = fixture.OfficeToolTests.setUp
    native = fixture.OfficeToolTests.native
    call = fixture.OfficeToolTests.call

    def deck(self, filename='input.pptx', titles=('A', 'B', 'C')):
        deck = Presentation()
        for title in titles:
            slide = deck.slides.add_slide(deck.slide_layouts[5])
            slide.shapes.title.text = title
        path = self.project / filename
        deck.save(path)
        return deck, path

    @staticmethod
    def text(slide):
        return '\n'.join(shape.text_frame.text for shape in slide.shapes if shape.has_text_frame)

    def assert_unique_package(self, path):
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            self.assertEqual(len(names), len(set(names)))
            self.assertIsNone(archive.testzip())

    def test_reordered_template_layouts_preserve_title_and_bullets(self):
        deck, path = self.deck(titles=('Original',))
        deck.slides[0].notes_slide.notes_text_frame.text = 'Original notes'
        ids = deck.slide_master._element.sldLayoutIdLst
        blank = list(ids)[6]
        ids.remove(blank)
        ids.insert(1, blank)
        deck.save(path)
        self.call('office_edit', {'path': path.name, 'operations': [{'op': 'add_slide', 'slide': {
            'title': 'Required title', 'bullets': ['Required bullet', {'text': 'Detail', 'level': 1}]}}]})
        result = Presentation(path)
        self.assertEqual(result.slides[0].shapes.title.text, 'Original')
        self.assertEqual(result.slides[0].notes_slide.notes_text_frame.text, 'Original notes')
        self.assertIn('Required title', self.text(result.slides[1]))
        self.assertIn('Required bullet', self.text(result.slides[1]))
        self.assertIn('Detail', self.text(result.slides[1]))
        self.assert_unique_package(path)

    def test_only_blank_layout_falls_back_to_textboxes_for_every_text_field(self):
        deck = Presentation()
        blank = deck.slide_layouts[6]
        deck.slides.add_slide(blank)
        ids = deck.slide_master._element.sldLayoutIdLst
        for entry in list(ids):
            if deck.slide_master.part.related_part(entry.rId) is not blank.part:
                rid = entry.rId
                ids.remove(entry)
                deck.slide_master.part.drop_rel(rid)
        path = self.project / 'blank-template.pptx'
        deck.save(path)
        self.call('office_edit', {'path': path.name, 'operations': [{'op': 'add_slide', 'slide': {
            'layout': 'title_content', 'title': 'Title fallback', 'subtitle': 'Subtitle fallback',
            'bullets': ['Bullet fallback'], 'text': 'Extra text', 'notes': 'New notes'}}]})
        added = Presentation(path).slides[1]
        self.assertEqual(added.slide_layout.name, 'Blank')
        for expected in ('Title fallback', 'Subtitle fallback', 'Bullet fallback', 'Extra text'):
            self.assertIn(expected, self.text(added))
        self.assertEqual(added.notes_slide.notes_text_frame.text, 'New notes')
        for shape in added.shapes:
            self.assertGreater(shape.width, 0)
            self.assertGreater(shape.height, 0)

    def test_body_placeholder_with_custom_index_is_used_by_type(self):
        deck, path = self.deck(titles=('Original',))
        layout = deck.slide_layouts[1]
        body = next(p for p in layout.placeholders if p.placeholder_format.type == PP_PLACEHOLDER.OBJECT)
        body._element.xpath('.//p:ph')[0].set('idx', '17')
        deck.save(path)
        self.call('office_edit', {'path': path.name, 'operations': [{'op': 'add_slide', 'slide': {
            'title': 'Title', 'bullets': ['Body at custom index']}}]})
        added = Presentation(path).slides[1]
        actual = next(p for p in added.placeholders if p.placeholder_format.idx == 17)
        self.assertEqual(actual.text_frame.text, 'Body at custom index')

    def test_image_and_table_combination_is_rejected_without_partial_write(self):
        _, path = self.deck()
        original = path.read_bytes()
        with self.assertRaisesRegex(ToolError, 'image.*table'):
            self.call('office_edit', {'path': path.name, 'operations': [{'op': 'add_slide', 'slide': {
                'title': 'Ambiguous media', 'image': 'dot.png', 'table': [['x']]}}]})
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse(any('.workbench-' in p.name for p in self.project.iterdir()))

    def test_delete_cleans_shared_click_hover_and_run_links_and_keeps_other_links(self):
        deck, path = self.deck()
        first, deleted, last = list(deck.slides)
        first.shapes.title.click_action.target_slide = deleted
        box = first.shapes.add_textbox(Inches(1), Inches(2), Inches(3), Inches(1))
        run = box.text_frame.paragraphs[0].add_run()
        run.text = 'Keep this link label'
        rid = first.part.relate_to(deleted.part, RT.SLIDE)
        for tag in ('hlinkClick', 'hlinkHover'):
            node = etree.SubElement(run._r.get_or_add_rPr(), '{' + A + '}' + tag)
            node.set('{' + R + '}id', rid)
            node.set('action', 'ppaction://hlinksldjump')
        keep = first.shapes.add_textbox(Inches(1), Inches(3), Inches(3), Inches(1))
        keep.text = 'Keep navigation to C'
        keep.click_action.target_slide = last
        external = first.shapes.add_textbox(Inches(1), Inches(4), Inches(3), Inches(1))
        external.text = 'External link'
        external.click_action.hyperlink.address = 'https://example.invalid/'
        last.shapes.title.click_action.target_slide = deleted
        deleted.notes_slide.notes_text_frame.text = 'Deleted notes'
        last.notes_slide.notes_text_frame.text = 'Preserved notes'
        deck.save(path)
        result = self.call('office_edit', {'path': path.name, 'operations': [{'op': 'delete_slide', 'index': 1}]})
        after = Presentation(path)
        self.assertEqual([slide.shapes.title.text for slide in after.slides], ['A', 'C'])
        self.assertEqual(result['operations'][0]['removed_internal_links'], 4)
        self.assertEqual(after.slides[0].shapes.title.click_action.action, PP_ACTION.NONE)
        self.assertEqual(after.slides[1].shapes.title.click_action.action, PP_ACTION.NONE)
        self.assertIn('Keep this link label', self.text(after.slides[0]))
        self.assertFalse(after.slides[0].shapes[1]._element.xpath('.//a:hlinkClick | .//a:hlinkHover'))
        self.assertEqual(after.slides[0].shapes[2].click_action.target_slide.shapes.title.text, 'C')
        self.assertEqual(after.slides[0].shapes[3].click_action.hyperlink.address, 'https://example.invalid/')
        self.assertEqual(after.slides[1].notes_slide.notes_text_frame.text, 'Preserved notes')
        with zipfile.ZipFile(path) as archive:
            self.assertFalse(any(b'Deleted notes' in archive.read(n) for n in archive.namelist() if n.endswith('.xml')))
        self.assert_unique_package(path)

    def test_repeated_move_delete_add_preserves_page_identity_and_unique_parts(self):
        deck, path = self.deck()
        deck.slides[0].shapes.title.click_action.target_slide = deck.slides[2]
        deck.slides[2].notes_slide.notes_text_frame.text = 'C notes'
        deck.save(path)
        self.call('office_edit', {'path': path.name, 'operations': [
            {'op': 'move_slide', 'index': 2, 'to': 0},
            {'op': 'delete_slide', 'index': 2},
            {'op': 'add_slide', 'position': 1, 'slide': {'title': 'D'}},
            {'op': 'delete_slide', 'index': 0},
            {'op': 'add_slide', 'slide': {'title': 'E', 'notes': 'E notes'}},
        ]})
        after = Presentation(path)
        self.assertEqual([slide.shapes.title.text for slide in after.slides], ['D', 'A', 'E'])
        self.assertEqual(after.slides[1].shapes.title.click_action.action, PP_ACTION.NONE)
        self.assertEqual(after.slides[2].notes_slide.notes_text_frame.text, 'E notes')
        self.assert_unique_package(path)

    def test_structural_operations_refuse_custom_show_sections_and_slide_ranges(self):
        for feature in ('custom_show', 'sections', 'slide_range'):
            for op in ({'op': 'delete_slide', 'index': 1}, {'op': 'move_slide', 'index': 1, 'to': 0},
                       {'op': 'add_slide', 'slide': {'title': 'New'}}):
                with self.subTest(feature=feature, operation=op['op']):
                    deck, path = self.deck(filename=feature + '.pptx')
                    if feature == 'custom_show':
                        listing = etree.SubElement(deck._element, '{' + P + '}custShowLst')
                        show = etree.SubElement(listing, '{' + P + '}custShow', name='Show', id='1')
                        slides = etree.SubElement(show, '{' + P + '}sldLst')
                        slide = etree.SubElement(slides, '{' + P + '}sld')
                        slide.set('{' + R + '}id', deck.slides._sldIdLst[1].rId)
                    elif feature == 'sections':
                        extension_list = etree.SubElement(deck._element, '{' + P + '}extLst')
                        extension = etree.SubElement(extension_list, '{' + P + '}ext', uri='{521415D9-36F7-43E2-AB2F-B90AF26B5E84}')
                        sections = etree.SubElement(extension, '{' + P14 + '}sectionLst')
                        section = etree.SubElement(sections, '{' + P14 + '}section', name='Section', id='{E667A1B0-341B-4DBB-95A8-E1FCF85F56B5}')
                        ids = etree.SubElement(section, '{' + P14 + '}sldIdLst')
                        etree.SubElement(ids, '{' + P14 + '}sldId', id=str(deck.slides[0].slide_id))
                    else:
                        properties = next(rel.target_part for rel in deck.part.rels.values()
                                          if rel.reltype == RT.PRES_PROPS)
                        root = etree.fromstring(properties.blob)
                        show = etree.SubElement(root, '{' + P + '}showPr')
                        etree.SubElement(show, '{' + P + '}sldRg', st='1', end='2')
                        properties._blob = etree.tostring(root, xml_declaration=True, encoding='UTF-8')
                    deck.save(path)
                    original = path.read_bytes()
                    with self.assertRaisesRegex(ToolError, '暂不能安全增删或移动'):
                        self.call('office_edit', {'path': path.name, 'operations': [op]})
                    self.assertEqual(path.read_bytes(), original)

    def test_unknown_inbound_reference_refuses_delete_and_keeps_original(self):
        deck, path = self.deck()
        first, target = deck.slides[0], deck.slides[1]
        rid = first.part.relate_to(target.part, RT.SLIDE)
        node = etree.SubElement(first._element, '{urn:synthetic-office-test}unsupportedReference')
        node.set('{' + R + '}id', rid)
        deck.save(path)
        original = path.read_bytes()
        with self.assertRaisesRegex(ToolError, '不属于点击/悬停跳转'):
            self.call('office_edit', {'path': path.name, 'operations': [{'op': 'delete_slide', 'index': 1}]})
        self.assertEqual(path.read_bytes(), original)

    def test_text_edit_keeps_custom_show_relationship(self):
        deck, path = self.deck()
        listing = etree.SubElement(deck._element, '{' + P + '}custShowLst')
        show = etree.SubElement(listing, '{' + P + '}custShow', name='Show', id='1')
        slides = etree.SubElement(show, '{' + P + '}sldLst')
        slide = etree.SubElement(slides, '{' + P + '}sld')
        rid = deck.slides._sldIdLst[1].rId
        slide.set('{' + R + '}id', rid)
        deck.save(path)
        self.call('office_edit', {'path': path.name, 'operations': [{'op': 'replace_text', 'find': 'B', 'replace': 'B updated'}]})
        after = Presentation(path)
        self.assertEqual(after.slides[1].shapes.title.text, 'B updated')
        self.assertEqual(after._element.xpath('./p:custShowLst/p:custShow/p:sldLst/p:sld')[0].get('{' + R + '}id'), rid)
        self.assertIs(after.part.related_part(rid), after.slides[1].part)


if __name__ == '__main__':
    unittest.main()
