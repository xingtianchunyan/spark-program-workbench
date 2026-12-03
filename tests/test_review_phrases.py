from pathlib import Path
import tempfile
import unittest

from spark_web.storage import PhraseConflict, Store


class ReviewPhraseStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(path=Path(self.tmp.name) / "test.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_private_notes_are_visible_only_to_owner(self):
        note = self.store.create_review_phrase(
            "hanssen", "拒绝超范围", "The committee has completed its review.")
        self.assertEqual(note["owner_username"], "hanssen")
        self.assertFalse(note["shared"])
        self.assertEqual(note["revision"], 1)
        self.assertEqual(self.store.review_phrases("hanssen")[0]["id"], note["id"])
        self.assertEqual(self.store.review_phrases("zz_tovarishch"), [])

    def test_individual_share_survives_share_all_toggle(self):
        shared = self.store.create_review_phrase("hanssen", "公开", "shared text")
        private = self.store.create_review_phrase("hanssen", "私有", "private text")
        shared = self.store.set_review_phrase_shared(shared["id"], shared["revision"], True, "hanssen")
        self.store.set_review_phrase_share_all("hanssen", True)
        visible = {note["id"]: note for note in self.store.review_phrases("zz_tovarishch")}
        self.assertEqual(visible[shared["id"]]["share_scope"], "shared")
        self.assertEqual(visible[private["id"]]["share_scope"], "share_all")
        self.store.set_review_phrase_share_all("hanssen", False)
        visible = self.store.review_phrases("zz_tovarishch")
        self.assertEqual([note["id"] for note in visible], [shared["id"]])
        self.assertEqual(visible[0]["share_scope"], "shared")

    def test_public_note_supports_collaborative_versioned_edit(self):
        note = self.store.create_review_phrase("hanssen", "套话", "第一版")
        note = self.store.set_review_phrase_shared(note["id"], note["revision"], True, "hanssen")
        edited = self.store.update_review_phrase(
            note["id"], note["revision"], "套话", "第二版", "zz_tovarishch")
        self.assertEqual(edited["content"], "第二版")
        self.assertEqual(edited["revision"], 3)
        self.assertEqual(edited["updated_by"], "zz_tovarishch")
        with self.assertRaises(PhraseConflict):
            self.store.update_review_phrase(note["id"], 1, "套话", "旧版本", "hanssen")

    def test_private_edit_share_and_delete_permissions(self):
        note = self.store.create_review_phrase("hanssen", "私有", "private")
        with self.assertRaises(PermissionError):
            self.store.update_review_phrase(note["id"], note["revision"], "私有", "改", "zz_tovarishch")
        with self.assertRaises(PermissionError):
            self.store.set_review_phrase_shared(note["id"], note["revision"], True, "zz_tovarishch")
        shared = self.store.set_review_phrase_shared(note["id"], note["revision"], True, "hanssen")
        with self.assertRaises(PermissionError):
            self.store.delete_review_phrase(shared["id"], "zz_tovarishch")
        self.store.delete_review_phrase(shared["id"], "hanssen")
        self.assertEqual(self.store.review_phrases("hanssen"), [])

    def test_validation_limits(self):
        with self.assertRaises(ValueError):
            self.store.create_review_phrase("hanssen", "空", "   ")
        with self.assertRaises(ValueError):
            self.store.create_review_phrase("hanssen", "长", "x" * 10001)
        with self.assertRaises(ValueError):
            self.store.create_review_phrase("hanssen", "t" * 201, "content")


if __name__ == "__main__":
    unittest.main()
