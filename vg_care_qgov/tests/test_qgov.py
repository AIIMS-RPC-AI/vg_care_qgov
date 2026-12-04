"""Governance rules, change-request flow and visibility. Synthetic data only."""

import uuid

from django.test import override_settings
from model_bakery import baker
from rest_framework.reverse import reverse

from care.emr.models.questionnaire import (
    Questionnaire,
    QuestionnaireFacilityOrganization,
    QuestionnaireResponse,
)
from care.security.permissions.base import PermissionController
from care.utils.tests.base import CareAPITestBase
from vg_care_qgov.models import QuestionnaireChangeRequest, QuestionnairePublication

EDIT = "can_edit_questionnaire_draft"
PUBLISH = "can_publish_questionnaire"


def question(link_id, text="Question"):
    return {
        "link_id": link_id,
        "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"qgov-{link_id}")),
        "text": text,
        "type": "string",
    }


class QGovTests(CareAPITestBase):
    def setUp(self):
        super().setUp()
        self.admin = self.create_super_user()
        self.facility = self.create_facility(user=self.admin)
        self.dept = self.create_facility_organization(
            facility=self.facility, org_type="dept", name="Eye"
        )
        self.other_dept = self.create_facility_organization(
            facility=self.facility, org_type="dept", name="Cardio"
        )
        self.editor = self.member("editor", self.dept, [EDIT])
        self.editor2 = self.member("editor2", self.dept, [EDIT])
        self.publisher = self.member("publisher", self.dept, [PUBLISH])
        self.publisher2 = self.member("publisher2", self.dept, [PUBLISH])
        self.both = self.member("both", self.dept, [EDIT, PUBLISH])
        self.other_publisher = self.member("other_pub", self.other_dept, [PUBLISH])
        self.url = reverse("questionnaire-list")

    def member(self, name, org, permissions):
        user = self.create_user(username=name)
        role = self.create_role_with_permissions(permissions, role_name=f"role-{name}")
        self.attach_role_facility_organization_user(org, user, role)
        return user

    def payload(self, status="draft", title="Intake", slug="qgov-form", questions=None):
        return {
            "title": title,
            "slug": slug,
            "status": status,
            "subject_type": "encounter",
            "auth_context": "facility_organization",
            "facility_organization": str(self.dept.external_id),
            "questions": questions or [question("1"), question("2")],
        }

    def as_(self, user):
        self.client.force_authenticate(user)

    def create(self, user, **kwargs):
        self.as_(user)
        return self.client.post(self.url, self.payload(**kwargs), format="json")

    def detail(self, qid):
        return reverse("questionnaire-detail", kwargs={"external_id": qid})

    def live(self, **kwargs):
        """An active questionnaire, created by the superuser (the loader path)."""
        response = self.create(self.admin, status="active", **kwargs)
        self.assertEqual(response.status_code, 200, response.data)
        return response.json()["id"]

    def put(self, user, qid, **kwargs):
        self.as_(user)
        return self.client.put(self.detail(qid), self.payload(**kwargs), format="json")

    def submit(self, user, qid, base_revision=None, **kwargs):
        self.as_(user)
        body = {
            "questionnaire": qid,
            "proposed": self.payload(status="active", **kwargs),
        }
        if base_revision is not None:
            body["base_revision"] = base_revision
        return self.client.post(
            reverse("vg_care_qgov-change-request-list"), body, format="json"
        )

    def cr_url(self, cr_id, name=""):
        suffix = f"-{name}" if name else "-detail"
        return reverse(
            f"vg_care_qgov-change-request{suffix}", kwargs={"external_id": cr_id}
        )

    def act(self, user, cr_id, name, comment="ok"):
        self.as_(user)
        return self.client.post(
            self.cr_url(cr_id, name), {"comment": comment}, format="json"
        )

    # ---- editor rules -------------------------------------------------------------

    def test_editor_creates_draft_but_not_active(self):
        self.assertEqual(self.create(self.editor).status_code, 200)
        refused = self.create(self.editor, status="active", slug="qgov-active")
        self.assertEqual(refused.status_code, 403)
        self.assertFalse(Questionnaire.objects.filter(slug="qgov-active").exists())

    def test_non_editor_cannot_create(self):
        self.assertEqual(self.create(self.other_publisher).status_code, 403)

    def test_editor_edits_draft_but_cannot_activate(self):
        qid = self.create(self.editor).json()["id"]
        # Core releases its update lock on commit, which a test transaction never reaches.
        with self.captureOnCommitCallbacks(execute=True):
            edited = self.put(
                self.editor,
                qid,
                title="Renamed",
                questions=[question("1"), question("3")],
            )
        self.assertEqual(edited.status_code, 200, edited.data)
        self.assertEqual(edited.json()["status"], "draft")
        activate = self.put(self.editor, qid, status="active")
        self.assertEqual(activate.status_code, 403, activate.data)
        self.assertEqual(Questionnaire.objects.get(external_id=qid).status, "draft")

    def test_editor_can_read_and_delete_draft(self):
        qid = self.create(self.editor).json()["id"]
        self.as_(self.editor)
        self.assertEqual(self.client.get(self.detail(qid)).status_code, 200)
        self.assertEqual(self.client.delete(self.detail(qid)).status_code, 204)

    def test_editor_direct_change_to_active_is_409(self):
        qid = self.live()
        for kwargs in ({"title": "Changed"}, {"status": "retired"}):
            response = self.put(self.editor, qid, **({"status": "active"} | kwargs))
            self.assertEqual(response.status_code, 409, response.data)
            self.assertIn("Submit a change request", str(response.data))
        self.as_(self.editor)
        self.assertEqual(self.client.delete(self.detail(qid)).status_code, 409)
        live = Questionnaire.objects.get(external_id=qid)
        self.assertEqual(
            (live.title, live.status, live.deleted), ("Intake", "active", False)
        )

    def test_superuser_direct_put_still_works(self):
        qid = self.live()
        response = self.put(
            self.admin, qid, status="active", title="Loader", questions=[question("9")]
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(
            Questionnaire.objects.get(external_id=qid).internal_revision, 2
        )

    def test_publisher_publishes_draft_and_it_is_recorded(self):
        qid = self.create(self.editor).json()["id"]
        self.as_(self.editor)
        url = reverse("vg_care_qgov-questionnaire-publish", kwargs={"external_id": qid})
        self.assertEqual(self.client.post(url).status_code, 403)
        self.as_(self.other_publisher)
        self.assertEqual(self.client.post(url).status_code, 404)
        self.as_(self.publisher)
        self.assertEqual(self.client.post(url).status_code, 200)
        self.assertEqual(Questionnaire.objects.get(external_id=qid).status, "active")
        publication = QuestionnairePublication.objects.get(
            questionnaire__external_id=qid
        )
        self.assertEqual(publication.published_by, self.publisher)
        self.assertEqual(self.client.post(url).status_code, 400)  # already live

    def test_faculty_is_a_doctor_who_edits_and_publishes(self):
        def holders(role_name):
            return {
                name
                for name, p in PermissionController.get_permissions().items()
                if any(r.name == role_name for r in p.roles)
            }

        doctor = holders("Doctor")
        self.assertIn("can_cosign_clinical_record", doctor)  # plugs loaded earlier too
        self.assertEqual(holders("Faculty"), doctor | {EDIT, PUBLISH})
        # Department-scoped, like any role: publishes this department's draft only.
        faculty = self.member("faculty", self.dept, sorted(holders("Faculty")))
        qid = self.create(faculty).json()["id"]
        url = reverse("vg_care_qgov-questionnaire-publish", kwargs={"external_id": qid})
        self.as_(faculty)
        self.assertEqual(self.client.post(url).status_code, 200)

    def test_capabilities_tell_the_builder_what_to_offer(self):
        qid = self.live()
        url = reverse(
            "vg_care_qgov-questionnaire-capabilities", kwargs={"external_id": qid}
        )
        for user, expected in (
            (self.editor, {"governed": True, "can_edit": True, "can_publish": False}),
            (self.publisher, {"governed": True, "can_edit": True, "can_publish": True}),
            (self.admin, {"governed": True, "can_edit": True, "can_publish": True}),
        ):
            self.as_(user)
            self.assertEqual(self.client.get(url).json(), expected)
        self.as_(self.other_publisher)
        self.assertEqual(self.client.get(url).status_code, 404)

    # ---- change requests ----------------------------------------------------------

    def test_change_request_approved_creates_new_revision(self):
        qid = self.live()
        live = Questionnaire.objects.get(external_id=qid)
        old_response = baker.make(
            QuestionnaireResponse, questionnaire=live, revision=live.internal_revision
        )
        submitted = self.submit(
            self.editor,
            qid,
            title="Intake v2",
            questions=[question("1"), question("5")],
        )
        self.assertEqual(submitted.status_code, 201, submitted.data)
        cr_id = submitted.json()["id"]
        # Nothing is live until a publisher approves.
        live.refresh_from_db()
        self.assertEqual((live.title, live.internal_revision), ("Intake", 1))

        self.assertEqual(self.act(self.editor, cr_id, "approve").status_code, 403)
        approved = self.act(self.publisher, cr_id, "approve", "looks good")
        self.assertEqual(approved.status_code, 200, approved.data)

        live.refresh_from_db()
        self.assertEqual((live.title, live.internal_revision), ("Intake v2", 2))
        self.assertEqual(live.updated_by, self.publisher)
        snapshot = Questionnaire.objects.get(latest_revision=live, internal_revision=1)
        self.assertEqual(snapshot.title, "Intake")
        self.assertEqual([x["link_id"] for x in snapshot.questions], ["1", "2"])
        old_response.refresh_from_db()
        self.assertEqual(old_response.revision, 1)
        cr = QuestionnaireChangeRequest.objects.get(external_id=cr_id)
        self.assertEqual(
            (cr.status, cr.reviewed_by, cr.review_comment),
            ("approved", self.publisher, "looks good"),
        )
        self.assertEqual(self.act(self.publisher, cr_id, "approve").status_code, 409)

    def test_self_approval_refused_unless_allowed(self):
        qid = self.live()
        cr_id = self.submit(self.both, qid, title="Mine").json()["id"]
        self.assertEqual(self.act(self.both, cr_id, "approve").status_code, 403)
        with override_settings(
            PLUGIN_CONFIGS={"vg_care_qgov": {"VG_QGOV_ALLOW_SELF_APPROVE": True}}
        ):
            self.assertEqual(self.act(self.both, cr_id, "approve").status_code, 200)

    def test_stale_base_revision_is_409(self):
        qid = self.live()
        cr_id = self.submit(self.editor, qid, title="Late").json()["id"]
        self.put(self.admin, qid, status="active", questions=[question("7")])
        response = self.act(self.publisher, cr_id, "approve")
        self.assertEqual(response.status_code, 409)
        self.assertIn("stale; rebase", str(response.data))
        self.assertEqual(Questionnaire.objects.get(external_id=qid).title, "Intake")
        # Submitting against a stale base is refused up front too.
        self.assertEqual(
            self.submit(self.editor, qid, base_revision=1).status_code, 409
        )

    def test_approval_supersedes_other_pending_requests(self):
        qid = self.live()
        first = self.submit(self.editor, qid, title="One").json()["id"]
        second = self.submit(self.editor2, qid, title="Two").json()["id"]
        self.assertEqual(self.act(self.publisher, first, "approve").status_code, 200)
        self.assertEqual(
            QuestionnaireChangeRequest.objects.get(external_id=second).status,
            "superseded",
        )

    def test_reject_needs_comment_and_withdraw_is_requester_only(self):
        qid = self.live()
        rejected = self.submit(self.editor, qid, title="No").json()["id"]
        self.assertEqual(
            self.act(self.publisher, rejected, "reject", "").status_code, 400
        )
        response = self.act(self.publisher, rejected, "reject", "not now")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "rejected")
        self.assertEqual(self.act(self.publisher, rejected, "approve").status_code, 409)

        withdrawn = self.submit(self.editor, qid, title="Oops").json()["id"]
        self.assertIn(
            self.act(self.editor2, withdrawn, "withdraw").status_code, (403, 404)
        )
        response = self.act(self.editor, withdrawn, "withdraw")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "withdrawn")
        self.assertEqual(Questionnaire.objects.get(external_id=qid).title, "Intake")

    def test_other_department_publisher_cannot_see_or_approve(self):
        qid = self.live()
        cr_id = self.submit(self.editor, qid, title="Dept only").json()["id"]
        self.as_(self.other_publisher)
        listed = self.client.get(reverse("vg_care_qgov-change-request-list"))
        self.assertEqual(listed.json()["count"], 0)
        self.assertEqual(self.client.get(self.cr_url(cr_id)).status_code, 404)
        self.assertEqual(
            self.act(self.other_publisher, cr_id, "approve").status_code, 404
        )
        self.assertEqual(
            self.act(self.other_publisher, cr_id, "reject").status_code, 404
        )

    def test_listing_scope_filters_and_pagination(self):
        qid = self.live()
        mine = self.submit(self.editor, qid, title="A").json()["id"]
        self.submit(self.editor2, qid, title="B")
        url = reverse("vg_care_qgov-change-request-list")
        self.as_(self.editor)
        self.assertEqual(
            [r["id"] for r in self.client.get(url).json()["results"]], [mine]
        )
        self.as_(self.publisher)
        self.assertEqual(self.client.get(url).json()["count"], 2)
        facility = str(self.facility.external_id)
        self.assertEqual(
            self.client.get(
                url, {"facility": facility, "status": "pending", "limit": 1}
            )
            .json()["results"]
            .__len__(),
            1,
        )
        self.assertEqual(
            self.client.get(url, {"status": "approved"}).json()["count"], 0
        )
        self.assertEqual(self.client.get(url, {"status": "bogus"}).status_code, 400)
        self.assertEqual(self.client.get(url, {"facility": "nope"}).status_code, 400)

    def test_invalid_change_request_payload_is_rejected(self):
        qid = self.live()
        self.as_(self.editor)
        body = {"questionnaire": qid, "proposed": {"title": "x"}}
        response = self.client.post(
            reverse("vg_care_qgov-change-request-list"), body, format="json"
        )
        self.assertEqual(response.status_code, 400)
        draft = self.create(self.editor, slug="qgov-d").json()["id"]
        self.assertEqual(self.submit(self.editor, draft).status_code, 400)
        self.assertEqual(self.submit(self.other_publisher, qid).status_code, 403)

    def test_detail_includes_diff_against_live_revision(self):
        qid = self.live()
        cr_id = self.submit(
            self.editor,
            qid,
            title="Intake v2",
            questions=[question("1", text="Reworded"), question("3")],
        ).json()["id"]
        self.as_(self.publisher)
        detail = self.client.get(self.cr_url(cr_id)).json()
        self.assertEqual(
            detail["can"], {"approve": True, "reject": True, "withdraw": False}
        )
        diff = detail["diff"]
        self.assertEqual(
            diff["fields"], {"title": {"from": "Intake", "to": "Intake v2"}}
        )
        self.assertEqual([q["link_id"] for q in diff["questions"]["added"]], ["3"])
        self.assertEqual([q["link_id"] for q in diff["questions"]["removed"]], ["2"])
        changed = diff["questions"]["changed"]
        self.assertEqual([c["link_id"] for c in changed], ["1"])
        self.assertEqual(
            changed[0]["fields"]["text"], {"from": "Question", "to": "Reworded"}
        )

    # ---- facility-organization links ----------------------------------------------

    def facility_form(self, status="active"):
        return baker.make(
            Questionnaire,
            slug=f"qgov-fac-{status}",
            status=status,
            auth_context="facility",
            facility=self.facility,
            questions=[],
        )

    def set_links(self, user, form, orgs):
        self.as_(user)
        return self.client.post(
            reverse(
                "questionnaire-set-facility-organizations",
                kwargs={"external_id": form.external_id},
            ),
            {"facility_organizations": [str(o.external_id) for o in orgs]},
            format="json",
        )

    def test_links_of_an_active_facility_form_need_a_publisher(self):
        root = self.facility.default_internal_organization
        editor = self.member("root_editor", root, [EDIT])
        publisher = self.member("root_pub", root, [PUBLISH])
        form = self.facility_form()
        QuestionnaireFacilityOrganization.objects.create(
            questionnaire=form, organization=self.dept
        )
        refused = self.set_links(editor, form, [self.other_dept])
        self.assertEqual(refused.status_code, 409, refused.content)
        self.assertEqual(
            list(
                QuestionnaireFacilityOrganization.objects.filter(
                    questionnaire=form
                ).values_list("organization_id", flat=True)
            ),
            [self.dept.id],
        )
        with self.captureOnCommitCallbacks(execute=True):
            ok = self.set_links(publisher, form, [self.other_dept])
        self.assertEqual(ok.status_code, 200, ok.content)
        self.assertEqual(
            list(
                QuestionnaireFacilityOrganization.objects.filter(
                    questionnaire=form
                ).values_list("organization_id", flat=True)
            ),
            [self.other_dept.id],
        )

    def test_link_guard_reads_the_locked_status_not_a_stale_copy(self):
        # Review finding 3: a form published after the caller loaded it is still guarded.
        from types import SimpleNamespace

        from vg_care_qgov import context
        from vg_care_qgov.guard import ChangeRequestRequired

        editor = self.member(
            "root_editor", self.facility.default_internal_organization, [EDIT]
        )
        stale = self.facility_form("draft")
        Questionnaire.objects.filter(pk=stale.pk).update(status="active")
        token = context._request.set(SimpleNamespace(user=editor))  # noqa: SLF001
        try:
            with self.assertRaises(ChangeRequestRequired):
                QuestionnaireFacilityOrganization.objects.create(
                    questionnaire=stale, organization=self.dept
                )
        finally:
            context._request.reset(token)  # noqa: SLF001

    def test_links_of_a_draft_facility_form_stay_open_to_an_editor(self):
        editor = self.member(
            "root_editor", self.facility.default_internal_organization, [EDIT]
        )
        form = self.facility_form("draft")
        with self.captureOnCommitCallbacks(execute=True):
            res = self.set_links(editor, form, [self.dept])
        self.assertEqual(res.status_code, 200, res.content)

    # ---- personal forms -----------------------------------------------------------

    def test_doctor_builds_a_personal_form_only_they_can_change(self):
        personal = "vg_can_write_personal_questionnaire"
        doctor = self.member("doc", self.dept, [personal, "can_read_questionnaire"])
        other = self.member("doc2", self.other_dept, [personal])

        def body(status="active"):
            return {
                **self.payload(status=status, slug="my-form"),
                "auth_context": "user",
                "facility": str(self.facility.external_id),
                "facility_organization": None,
            }

        # Outside governance: a personal form may go live without a publisher.
        self.as_(doctor)
        created = self.client.post(self.url, body(), format="json")
        self.assertEqual(created.status_code, 200, created.content)
        qid = created.json()["id"]
        self.as_(other)
        self.assertEqual(
            self.client.put(self.detail(qid), body(), format="json").status_code, 403
        )
        self.as_(doctor)
        res = self.client.put(self.detail(qid), body("draft"), format="json")
        self.assertEqual(res.status_code, 200, res.content)
        caps = reverse(
            "vg_care_qgov-questionnaire-capabilities", kwargs={"external_id": qid}
        )
        self.assertFalse(self.client.get(caps).json()["governed"])
        # An edit cannot move it into a governed context (the update spec has no auth_context).
        self.client.put(
            self.detail(qid),
            {
                **body(),
                "auth_context": "facility_organization",
                "facility_organization": str(self.dept.external_id),
            },
            format="json",
        )
        self.assertEqual(
            Questionnaire.objects.get(external_id=qid).auth_context, "user"
        )
        # Without the permission (here, an editor of department forms): refused.
        self.as_(self.publisher)
        res = self.client.post(self.url, {**body(), "slug": "x-form"}, format="json")
        self.assertEqual(res.status_code, 403)
