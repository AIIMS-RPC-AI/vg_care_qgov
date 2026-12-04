"""Who may change what on a Questionnaire, enforced on every HTTP save.

Core's questionnaire authorization never sees the requested status, so the rules sit in a
pre_save check that knows the acting user (see `context`):

* only facility and department questionnaires are governed; personal (user) and instance
  forms are outside it;
* changing which departments a facility form is shared with (QuestionnaireFacilityOrganization
  rows) counts as editing it: only a publisher while the form is `active`;
* creating: only as `draft`, unless the user can publish the owner;
* saving a row that is `active` in the database (edit, retire, delete): only a publisher;
  everyone else gets 409 and must submit a change request;
* moving a row to `active` (draft -> active): only a publisher.

Superusers and non-HTTP code (no request user) are not checked, so the loader script that
PUTs with a superuser token keeps working. Revision snapshots (rows with latest_revision set)
and org-cache refreshes are not checked. Bulk QuerySet.update() and raw SQL bypass signals.
Cost: one indexed lookup per guarded save.
"""

from django.db import transaction
from django.db.models.signals import pre_delete, pre_save
from rest_framework.exceptions import APIException, PermissionDenied

from care.emr.models import Questionnaire
from care.emr.models.questionnaire import QuestionnaireFacilityOrganization
from care.security.authorization import AuthorizationController

GOVERNED_CONTEXTS = {"facility", "facility_organization"}
CACHE_ONLY_FIELDS = {"internal_organization_cache", "organization_cache"}


class ChangeRequestRequired(APIException):
    status_code = 409
    default_code = "change_request_required"
    default_detail = "Submit a change request"


def check_questionnaire_save(sender, instance, update_fields=None, **kwargs):
    from vg_care_qgov.context import current_user

    if instance.auth_context not in GOVERNED_CONTEXTS:
        return
    user = current_user()
    if user is None or user.is_superuser or instance.latest_revision_id:
        return
    if update_fields and set(update_fields) <= CACHE_ONLY_FIELDS:
        return
    publisher = AuthorizationController.call(
        "can_publish_questionnaire", user, instance
    )
    if publisher:
        return
    if instance._state.adding:  # noqa: SLF001
        if instance.status != "draft":
            raise PermissionDenied(
                "Only a publisher can create an active questionnaire"
            )
        return
    # Lock the row so a concurrent publish cannot flip the status between this read and the save.
    old_status = (
        Questionnaire.objects.select_for_update()
        .filter(pk=instance.pk)
        .values_list("status", flat=True)
        .first()
    )
    if old_status == "active":
        raise ChangeRequestRequired
    if instance.status == "active":
        raise PermissionDenied("Only a publisher can publish a questionnaire")


pre_save.connect(
    check_questionnaire_save, sender=Questionnaire, dispatch_uid="vg_care_qgov_guard"
)


def check_link_change(sender, instance, **kwargs):
    """Re-sharing an active facility form with other departments is an edit: publishers only."""
    from vg_care_qgov.context import current_user

    user = current_user()
    questionnaire = instance.questionnaire
    if (
        user is None
        or user.is_superuser
        or questionnaire.auth_context not in GOVERNED_CONTEXTS
    ):
        return
    # Read the status under the row lock publishing takes (review finding 3), not from the
    # possibly stale in-memory form. Inside the caller's transaction the lock lasts until it ends.
    with transaction.atomic():
        status = (
            Questionnaire.objects.select_for_update()
            .filter(pk=questionnaire.pk)
            .values_list("status", flat=True)
            .first()
        )
    if status != "active":
        return
    if not AuthorizationController.call(
        "can_publish_questionnaire", user, questionnaire
    ):
        raise ChangeRequestRequired


for signal, uid in ((pre_save, "save"), (pre_delete, "delete")):
    signal.connect(
        check_link_change,
        sender=QuestionnaireFacilityOrganization,
        dispatch_uid=f"vg_care_qgov_link_{uid}",
    )
