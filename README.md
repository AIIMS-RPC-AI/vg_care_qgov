# vg_care_qgov

CARE backend plug for **questionnaire governance**: only designated editors create or edit
questionnaires, only designated publishers make one (or a change to one) live.

## Roles and permissions

| Permission | Roles |
| --- | --- |
| `can_edit_questionnaire_draft` | Admin, Facility Admin, **Form Editor**, **Faculty** |
| `can_publish_questionnaire` | Admin, Facility Admin, **Form Publisher**, **Faculty** |

**Faculty** is a Doctor who also edits and publishes forms: it gets every permission Doctor has
(core and plugs loaded before this one) plus the two above. It exists because core allows one
membership per user per department, so Doctor and Form Publisher can't be held side by side.
`vg_care_sso` gives it to doctors whose `designation` is a Professor grade
(`SSO_DESIGNATION_ROLE_MAP`).

Form Editor and Form Publisher are new roles (also able to read questionnaires). Assign them
per facility organization like any role: a department editor holds Form Editor in the
department only, so core's org-scoped authz limits them to that department's forms (and a
facility-level form needs the role in the facility's root organization). Run
`python manage.py sync_permissions_roles` after installing.

## Rules (server-side, every HTTP save of a `Questionnaire`)

1. New questionnaire: an editor may only create `draft`.
2. Draft: an editor edits freely; draft -> `active` needs a publisher.
3. Active: a direct PUT/PATCH/DELETE by a non-publisher is 409 "Submit a change request",
   including setting `retired`.
4. A change request carries the full write payload; a publisher other than the requester
   approves it (`VG_QGOV_ALLOW_SELF_APPROVE=False`), which replays it through core's
   `QuestionnaireViewSet.handle_update` (new revision, old one kept, `updated_by` = publisher).

Enforced by a `pre_save` signal (`guard.py`) that learns the acting user from a small
middleware (`context.py`, appended to `settings.MIDDLEWARE` in `ready()`). **Bypasses:**
superusers; code with no HTTP request (management commands, Celery, shell); bulk
`QuerySet.update()` and raw SQL. Publishers (any scope) may also PUT live questionnaires directly.
Not covered: `instance`-level questionnaires (superuser-only in core) and personal (`user`)
forms. For personal forms the plug adds `vg_can_write_personal_questionnaire` (Doctor, Faculty,
Admin, Facility Admin): core asks for `can_write_questionnaire` anywhere in the facility, which
only Admin and Facility Admin hold. Core still lets only the creator change one, and
`capabilities` returns `governed: false`, so the builder keeps its own Save. care_fe mounts them at
`/facility/<id>/settings/my_questionnaires`.

`QGovAccess` (an override of core's questionnaire authz) lets editors and publishers pass
core's write checks and read questionnaires; it keeps core's org scoping.

## Endpoints (`/api/vg_care_qgov/`)

| Method | Path | Who |
| --- | --- | --- |
| POST | `change-requests/` `{questionnaire, proposed, base_revision?}` | editor of the questionnaire; payload validated with `QuestionnaireWriteSpec`; active facility/department questionnaires only |
| GET | `change-requests/?facility=&status=&limit=&offset=` | own requests, plus those in orgs where the caller publishes; paginated (max 100) |
| GET | `change-requests/{id}/` | same visibility; adds `proposed`, `diff` against the live revision and `can` (`approve`/`reject`/`withdraw` for the caller) |
| POST | `change-requests/{id}/approve/` `{comment}` | publisher, not the requester; 409 "stale; rebase" if `base_revision` != live `internal_revision` |
| POST | `change-requests/{id}/reject/` `{comment}` | publisher; comment required |
| POST | `change-requests/{id}/withdraw/` | requester |
| GET | `questionnaires/{id}/capabilities/` | `{can_edit, can_publish}` for the caller; the builder uses it to pick Save / Submit for approval / Publish |
| POST | `questionnaires/{id}/publish/` | publisher; draft -> active, recorded in `QuestionnairePublication` |

Approving supersedes the other pending requests for that questionnaire. Approve, reject,
withdraw and publish are logged (`vg_care_qgov` logger, and `audit_log` when `AUDIT_LOG_ENABLED`).

Direct publish records a `QuestionnairePublication` row (a draft has no change request to
carry the approval); an approved change request is its own publication record.

## Settings

`PLUGIN_CONFIGS["vg_care_qgov"]`, then environment, then default.

| Setting | Default | Purpose |
| --- | --- | --- |
| `VG_QGOV_ALLOW_SELF_APPROVE` | `False` | let a publisher approve their own change request |

## Tests

Run inside the backend container, see the repo notes: `docker cp` the folder to `/plugins/vg_care_qgov`,
`pip install -e`, then `manage.py test vg_care_qgov.tests --keepdb` with the plug in `ADDITIONAL_PLUGS`.

## Scope and intentional differences from core

Only facility and department questionnaires are governed. Personal (`user`) and instance forms
are untouched by the plug. Changing the departments a facility form is shared with
(`set_facility_organizations`) counts as an edit: while the form is active only a publisher may do it.

A role that holds only core's `can_write_questionnaire` (no Form Editor / Form Publisher
permission) still passes core's write checks but is not a publisher, so it can no longer create
or activate an `active` facility or department questionnaire. Two tests in
`care.emr.tests.test_questionnaire_scopes` build exactly such roles and fail with the plug loaded:
`test_facility_questionnaire_write_requires_facility_root_role` and
`test_organization_questionnaire_write_requires_matching_organization_role`. This is intended
policy, not a regression. Admin and Facility Admin hold both new permissions and are unaffected.
