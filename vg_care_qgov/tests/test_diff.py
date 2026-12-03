from django.test import SimpleTestCase

from vg_care_qgov.diff import diff_questionnaire


def q(link_id, text="t", **kw):
    return {"link_id": link_id, "text": text, "type": "string", **kw}


class DiffTests(SimpleTestCase):
    def test_empty_when_same(self):
        live = {"title": "A", "status": "active", "questions": [q("1")]}
        out = diff_questionnaire(live, live | {"description": ""})
        self.assertEqual(out["fields"], {})
        self.assertEqual(
            out["questions"],
            {"added": [], "removed": [], "changed": [], "reordered": False},
        )

    def test_fields_added_removed_changed_nested_and_reorder(self):
        live = {
            "title": "A",
            "status": "active",
            "questions": [q("1"), q("g", type="group", questions=[q("2"), q("3")])],
        }
        proposed = {
            "title": "B",
            "status": "retired",
            "questions": [
                q("g", type="group", questions=[q("3", text="new"), q("4")]),
                q("1"),
            ],
        }
        out = diff_questionnaire(live, proposed)
        self.assertEqual(out["fields"]["title"], {"from": "A", "to": "B"})
        self.assertEqual(out["fields"]["status"], {"from": "active", "to": "retired"})
        self.assertEqual([x["link_id"] for x in out["questions"]["added"]], ["4"])
        self.assertEqual([x["link_id"] for x in out["questions"]["removed"]], ["2"])
        changed = out["questions"]["changed"]
        self.assertEqual([c["link_id"] for c in changed], ["3"])
        self.assertEqual(changed[0]["fields"]["text"], {"from": "t", "to": "new"})
        self.assertTrue(out["questions"]["reordered"])

    def test_omitted_top_level_field_is_unchanged(self):
        live = {
            "title": "A",
            "description": "keep",
            "status": "active",
            "questions": [],
        }
        out = diff_questionnaire(
            live, {"title": "A", "status": "active", "questions": []}
        )
        self.assertEqual(out["fields"], {})
