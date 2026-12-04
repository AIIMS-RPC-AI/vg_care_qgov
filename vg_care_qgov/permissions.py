"""Form Editor / Form Publisher roles, their permissions, and the questionnaire authz override.

Core lets only `can_write_questionnaire` holders (Admin, Facility Admin) write a
questionnaire, and its authz methods cannot be extended with roles. So `QGovAccess` replaces
the two write checks with "edit draft, publish OR core write", scoped exactly as core scopes them
(facility questionnaires: root org of the facility; department questionnaires: the
department or an ancestor). What an editor may then do to a questionnaire is decided by
`vg_care_qgov.guard`.
"""

import enum

from care.emr.models.organization import FacilityOrganizationUser
from care.security.authorization.base import AuthorizationController
from care.security.authorization.questionnaire import QuestionnaireAccess
from care.security.permissions.base import PermissionController
from care.security.permissions.constants import Permission, PermissionContext
from care.security.permissions.questionnaire import QuestionnairePermissions
from care.security.roles.role import (
    ADMIN_ROLE,
    DOCTOR_ROLE,
    FACILITY_ADMIN_ROLE,
    Role,
    RoleContext,
    RoleController,
)

FORM_EDITOR_ROLE = Role(
    name="Form Editor",
    description="Can create and edit draft questionnaires and propose changes to live ones",
    contexts=[RoleContext.FACILITY],
)
FORM_PUBLISHER_ROLE = Role(
    name="Form Publisher",
    description="Can publish questionnaires and approve changes to live ones",
    contexts=[RoleContext.FACILITY],
)

# One role per department (core allows a single membership), so faculty can't hold Doctor and
# Form Publisher side by side. Faculty = every Doctor permission + edit + publish; vg_care_sso
# gives it to doctors whose designation is a Professor grade (SSO_DESIGNATION_ROLE_MAP).
FACULTY_ROLE = Role(
    name="Faculty",
    description="A doctor who also edits and publishes their departments' questionnaires",
    contexts=[RoleContext.FACILITY],
)


class QGovPermissions(enum.Enum):
    can_edit_questionnaire_draft = Permission(
        "Can Edit Draft Questionnaires",
        "Create questionnaires as drafts, edit drafts, and submit change requests for live ones",
        PermissionContext.QUESTIONNAIRE,
        [ADMIN_ROLE, FACILITY_ADMIN_ROLE, FORM_EDITOR_ROLE, FACULTY_ROLE],
    )
    can_publish_questionnaire = Permission(
        "Can Publish Questionnaires",
        "Make a questionnaire live and approve or reject change requests",
        PermissionContext.QUESTIONNAIRE,
        [ADMIN_ROLE, FACILITY_ADMIN_ROLE, FORM_PUBLISHER_ROLE, FACULTY_ROLE],
    )
    # Personal forms (auth_context "user") are outside governance (POLICY.md): only their
    # creator edits them. Core lets only Admin and Facility Admin make them.
    vg_can_write_personal_questionnaire = Permission(
        "Can Write Personal Questionnaires",
        "Create and edit one's own questionnaires in a facility",
        PermissionContext.QUESTIONNAIRE,
        [ADMIN_ROLE, FACILITY_ADMIN_ROLE, DOCTOR_ROLE, FACULTY_ROLE],
    )


EDIT = QGovPermissions.can_edit_questionnaire_draft.name
PUBLISH = QGovPermissions.can_publish_questionnaire.name
READ = QuestionnairePermissions.can_read_questionnaire.name
PERSONAL = (
    QGovPermissions.vg_can_write_personal_questionnaire.name,
    QuestionnairePermissions.can_write_questionnaire.name,
)
# Roles that already held core's write permission keep passing core's write check; the
# guard still stops them from publishing.
WRITE = (EDIT, PUBLISH, QuestionnairePermissions.can_write_questionnaire.name)


class QGovAccess(QuestionnaireAccess):
    def get_role_from_permissions(self, permissions):
        roles = super().get_role_from_permissions(permissions)
        if permissions == [READ]:
            # Editors and publishers must be able to see the forms they govern; core's read
            # role list cannot take our roles, and a user holds one role per department.
            roles = list(
                {
                    *roles,
                    *super().get_role_from_permissions([EDIT]),
                    *super().get_role_from_permissions([PUBLISH]),
                }
            )
        return roles

    def _holds_any(self, user, permissions, **filters):
        return any(
            self.check_permission_in_facility_organization([p], user, **filters)
            for p in permissions
        )

    def can_access_facility_questionnaire(
        self, user, facility, questionnaire, read_only
    ):
        if read_only:
            return super().can_access_facility_questionnaire(
                user, facility, questionnaire, read_only
            )
        return self._holds_any(user, WRITE, facility=facility, root=True)

    def can_access_facility_organization_questionnaire(
        self, user, facility_organization, read_only
    ):
        if read_only:
            return super().can_access_facility_organization_questionnaire(
                user, facility_organization, read_only
            )
        return self._holds_any(
            user,
            WRITE,
            facility=facility_organization.facility,
            orgs=[*facility_organization.parent_cache, facility_organization.id],
        )

    def can_access_user_questionnaire_in_faciltiy(self, user, facility, read_only):
        """Personal forms: a membership anywhere in the facility with the personal-form
        permission. Core still lets only the creator change one."""
        if read_only:
            return super().can_access_user_questionnaire_in_faciltiy(
                user, facility, read_only
            )
        return self._holds_any(user, PERSONAL, facility=facility)

    def can_publish_questionnaire(self, user, questionnaire):
        """Publisher for this questionnaire's owner: its department chain, or the facility root."""
        if user.is_superuser:
            return True
        if questionnaire.facility_organization_id:
            org = questionnaire.facility_organization
            return self.check_permission_in_facility_organization(
                [PUBLISH], user, orgs=[*org.parent_cache, org.id]
            )
        if questionnaire.facility_id:
            return self.check_permission_in_facility_organization(
                [PUBLISH], user, facility=questionnaire.facility, root=True
            )
        return False

    def get_questionnaire_publish_scope(self, user):
        """(department org ids, facility ids) where `user` publishes; None for a superuser."""
        if user.is_superuser:
            return None
        rows = FacilityOrganizationUser.objects.filter(
            user=user, role_id__in=self.get_role_from_permissions([PUBLISH])
        ).values_list(
            "organization_id", "organization__org_type", "organization__facility_id"
        )
        orgs = [org_id for org_id, _, _ in rows]
        root_facilities = [fac for _, org_type, fac in rows if org_type == "root"]
        return orgs, root_facilities


def grant_doctor_permissions_to_faculty():
    """Add Faculty wherever Doctor is listed: core and every plug registered so far (plugs load
    in order, so a plug listed after this one that grants Doctor must call this again)."""
    for handler in (
        PermissionController.internal_permission_handlers
        + PermissionController.override_permission_handlers
    ):
        for permission in handler:
            roles = permission.value.roles
            names = {r.name for r in roles}
            if DOCTOR_ROLE.name in names and FACULTY_ROLE.name not in names:
                roles.append(FACULTY_ROLE)


PermissionController.register_permission_handler(QGovPermissions)
grant_doctor_permissions_to_faculty()
RoleController.register_role(FORM_EDITOR_ROLE)
RoleController.register_role(FORM_PUBLISHER_ROLE)
RoleController.register_role(FACULTY_ROLE)
AuthorizationController.register_override_controller(QGovAccess)
