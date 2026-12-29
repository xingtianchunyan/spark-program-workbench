"""Exercise the independent Notion cell preview with the offline browser fixture."""
import unittest
from test_unsaved_edits_ui import EditGuardUI as _Base


class CellUI(unittest.TestCase):
    setUpClass = classmethod(_Base.setUpClass.__func__)
    setUp = _Base.setUp
    tearDown = _Base.tearDown
    serve = _Base.serve
    protected = _Base.protected

    def test_raw_column_and_html_survive_preview_cancel_and_confirmation(self):
        p = self.page
        old = '<a href="https://example.test">A &amp; B</a>'
        table = dict(title="示范表", columns=[dict(key="c1", name="标题", type="text")],
                     rows=[dict(_row_id="abc", c1=old)])
        plans, writes, dialogs = [], [], []
        p.route('**/api/notion/preview-table?*', lambda r:r.fulfill(json=table))
        def preview(route):
            req = route.request.post_data_json
            plans.append(req)
            route.fulfill(json=dict(req, ticket="cell", table="示范表", proposed={"标题":"新标题"}))
        p.route('**/api/notion/preview-edit-plan', preview)
        p.route('**/api/notion/preview-edit', lambda r:(writes.append(r.request.post_data_json),
                                                       r.fulfill(json={"ok":True})))
        p.click('#nav [data-section=more]')
        p.click('[data-view=notion]')
        p.evaluate("previewTabs=[{key:'demo',label:'示范表'}];renderPreviewTabs()")
        def answer(dialog):
            dialogs.append(dialog.message)
            dialog.dismiss() if len(dialogs) == 1 else dialog.accept()
        p.on('dialog',answer)
        for index in range(2):
            p.locator('#previewFrames td').dblclick(position={"x":110,"y":10})
            editor = p.locator('#previewFrames .cell-editor')
            self.assertEqual(editor.input_value(), "A & B")
            editor.fill("新标题")
            editor.press("Enter")
            p.wait_for_function("document.querySelector('#previewFrames td')?.textContent==='A & B'")
            self.assertEqual(len(writes), index)
            self.assertIn('原值 "A & B"',dialogs[index])
            self.assertIn('新值 "新标题"',dialogs[index])
        self.assertEqual(plans[0]["old"],old)
        self.assertEqual(plans[0]["column_key"],"c1")
        self.assertEqual(writes,[dict(plans[1],confirm=True,ticket="cell")])


del _Base
