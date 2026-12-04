"""Endpoints under /api/vg_care_qgov/ (core mounts this module; do not repeat the prefix).

Change requests: an editor proposes the full write payload for a live questionnaire, a
publisher in the owner's department (or the facility root) approves it. Approval replays the
payload through core's own QuestionnaireViewSet.handle_update, so the result is a normal new
revision and the old one stays resolvable for existing responses.
"""

import logging
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils.timezone import now
from pydantic import UUID4, BaseModel, Field
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.pagination import LimitOffsetPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet

from care.emr.api.viewsets.base import emr_exception_handler
from care.emr.api.viewsets.questionnaire.questionnaire import QuestionnaireViewSet
from care.emr.models import Questionnaire
from care.emr.resources.questionnaire.spec import QuestionnaireWriteSpec
from care.security.authorization import AuthorizationController
from care.utils.shortcuts import get_object_or_404
from vg_care_qgov.diff import diff_questionnaire
from vg_care_qgov.guard import GOVERNED_CONTEXTS
from vg_care_qgov.models import QuestionnaireChangeRequest as ChangeRequest
from vg_care_qgov.models import QuestionnairePublication
from vg_care_qgov.settings import plugin_settings

logger = logging.getLogger(__name__)


class Conflict(APIException):
    status_code = 409
    default_code = "conflict"


class Page(LimitOffsetPagination):
    default_limit = 20
    max_limit = 100  # clamped server-side


def audit(event, user, cr):
    """Always to the plug logger; to core's audit_log logger too when AUDIT_LOG_ENABLED."""
    msg = "questionnaire change request %s: user=%s request=%s questionnaire=%s base_revision=%s"
    args = (
        event,
        user.external_id,
        cr.external_id,
        cr.questionnaire.external_id,
        cr.base_revision,
    )
    logger.info(msg, *args)
    if settings.AUDIT_LOG_ENABLED:
        logging.getLogger("audit_log").info(msg, *args)


def user_ref(user):
    if user is None:
        return None
    return {
        "id": str(user.external_id),
        "username": user.username,
        "first_name": user.first_name,
        "last_name": user.last_name,
    }


def live_payload(questionnaire):
    return {
        f: getattr(questionnaire, f)
        for f in (
            "title",
            "description",
            "status",
            "styling_metadata",
            "actions",
            "questions",
        )
    }


def normalise(proposed):
    """The payload as core would store it; the raw payload if it no longer validates."""
    try:
        return QuestionnaireWriteSpec.model_validate(proposed).model_dump(
            mode="json", exclude_defaults=True
        )
    except Exception:
        logger.warning("change request payload no longer validates", exc_info=True)
        return proposed


def allowed_actions(cr, user):
    """What `user` may do with this request now, so the UI shows only real options."""
    if cr.status != ChangeRequest.PENDING:
        return {"approve": False, "reject": False, "withdraw": False}
    publisher = AuthorizationController.call(
        "can_publish_questionnaire", user, cr.questionnaire
    )
    mine = cr.requested_by_id == user.id
    return {
        "approve": publisher
        and (not mine or plugin_settings.VG_QGOV_ALLOW_SELF_APPROVE),
        "reject": publisher,
        "withdraw": mine,
    }


def serialize(cr, detail=False, user=None):
    data = {
        "id": str(cr.external_id),
        "questionnaire": str(cr.questionnaire.external_id),
        "questionnaire_title": cr.questionnaire.title,
        "facility": str(cr.facility.external_id),
        "status": cr.status,
        "base_revision": cr.base_revision,
        "current_revision": cr.questionnaire.internal_revision,
        "requested_by": user_ref(cr.requested_by),
        "reviewed_by": user_ref(cr.reviewed_by),
        "review_comment": cr.review_comment,
        "reviewed_at": cr.reviewed_at,
        "created_date": cr.created_date,
        "modified_date": cr.modified_date,
    }
    if detail:
        data["proposed"] = cr.proposed
        data["diff"] = diff_questionnaire(
            live_payload(cr.questionnaire), normalise(cr.proposed)
        )
        data["can"] = allowed_actions(cr, user)
    return data


def can_edit(user, questionnaire):
    """Core's write check for the questionnaire's scope (our override: edit/publish/write)."""
    if questionnaire.auth_context == "facility_organization":
        return AuthorizationController.call(
            "can_access_facility_organization_questionnaire",
            user,
            questionnaire.facility_organization,
            read_only=False,
        )
    return AuthorizationController.call(
        "can_access_facility_questionnaire",
        user,
        questionnaire.facility,
        questionnaire,
        read_only=False,
    )


class CreateBody(BaseModel):
    questionnaire: UUID4
    proposed: dict
    base_revision: int | None = None


class ReviewBody(BaseModel):
    comment: str = Field("", max_length=2000)


class ChangeRequestViewSet(GenericViewSet):
    lookup_field = "external_id"
    lookup_value_regex = "[0-9a-f-]{36}"
    permission_classes = [IsAuthenticated]
    pagination_class = Page

    def get_exception_handler(self):
        return emr_exception_handler

    def get_queryset(self):
        """Own requests, plus those of questionnaires the user can publish."""
        user = self.request.user
        qs = ChangeRequest.objects.select_related(
            "questionnaire", "facility", "requested_by", "reviewed_by"
        ).order_by("-created_date")
        scope = AuthorizationController.call("get_questionnaire_publish_scope", user)
        if scope is not None:
            orgs, root_facilities = scope
            qs = qs.filter(
                Q(requested_by=user)
                | Q(
                    questionnaire__auth_context="facility_organization",
                    questionnaire__internal_organization_cache__overlap=orgs,
                )
                | Q(
                    questionnaire__auth_context="facility",
                    facility_id__in=root_facilities,
                )
            )
        return qs

    def list(self, request):
        qs = self.get_queryset()
        facility = request.query_params.get("facility")
        if facility:
            try:
                qs = qs.filter(facility__external_id=UUID(facility))
            except ValueError as e:
                raise ValidationError("Invalid facility") from e
        status = request.query_params.get("status")
        if status:
            if status not in ChangeRequest.STATUSES:
                raise ValidationError("Invalid status")
            qs = qs.filter(status=status)
        page = self.paginate_queryset(qs)
        return self.get_paginated_response([serialize(cr) for cr in page])

    def retrieve(self, request, external_id=None):
        return Response(serialize(self.get_object(), detail=True, user=request.user))

    def create(self, request):
        body = CreateBody.model_validate(request.data)
        questionnaire = get_object_or_404(
            Questionnaire, external_id=body.questionnaire, latest_revision__isnull=True
        )
        if questionnaire.auth_context not in GOVERNED_CONTEXTS:
            raise ValidationError(
                "Only facility and department questionnaires take change requests"
            )
        if not can_edit(request.user, questionnaire):
            raise PermissionDenied("Permission denied to edit this questionnaire")
        if questionnaire.status != "active":
            raise ValidationError("Only an active questionnaire takes a change request")
        QuestionnaireWriteSpec.model_validate(body.proposed)
        if (
            body.base_revision is not None
            and body.base_revision != questionnaire.internal_revision
        ):
            raise Conflict("stale; rebase")
        cr = ChangeRequest.objects.create(
            questionnaire=questionnaire,
            facility=questionnaire.facility,
            proposed=body.proposed,
            base_revision=questionnaire.internal_revision,
            requested_by=request.user,
            created_by=request.user,
            updated_by=request.user,
        )
        audit("submitted", request.user, cr)
        return Response(serialize(cr, detail=True, user=request.user), status=201)

    def locked_pending(self, request, external_id):
        """The request, row-locked, after the visibility check; 409 unless pending."""
        visible = self.get_object()
        cr = (
            ChangeRequest.objects.select_for_update(of=("self",))
            .select_related("questionnaire", "facility", "requested_by", "reviewed_by")
            .get(pk=visible.pk)
        )
        if cr.status != ChangeRequest.PENDING:
            msg = f"Change request is {cr.status}"
            raise Conflict(msg)
        return cr

    def finish(self, cr, user, status, comment):
        cr.status = status
        cr.reviewed_by = user
        cr.review_comment = comment
        cr.reviewed_at = now()
        cr.updated_by = user
        cr.save()

    @action(detail=True, methods=["post"])
    def approve(self, request, external_id=None):
        body = ReviewBody.model_validate(request.data)
        user = request.user
        with transaction.atomic():
            cr = self.locked_pending(request, external_id)
            questionnaire = Questionnaire.objects.select_for_update().get(
                pk=cr.questionnaire_id
            )
            if questionnaire.deleted or questionnaire.latest_revision_id:
                raise Conflict("Questionnaire is no longer live")
            if not AuthorizationController.call(
                "can_publish_questionnaire", user, questionnaire
            ):
                raise PermissionDenied("Only a publisher can approve")
            if (
                cr.requested_by_id == user.id
                and not plugin_settings.VG_QGOV_ALLOW_SELF_APPROVE
            ):
                raise PermissionDenied("You cannot approve your own change request")
            if cr.base_revision != questionnaire.internal_revision:
                raise Conflict("stale; rebase")
            # Core's own update path: validates, snapshots the old revision, bumps the
            # revision, sets updated_by to this request's user (the publisher).
            viewset = QuestionnaireViewSet()
            viewset.request = request
            viewset.kwargs = {}
            viewset.format_kwarg = None
            viewset.action = "update"
            viewset.handle_update(questionnaire, dict(cr.proposed))
            self.finish(cr, user, ChangeRequest.APPROVED, body.comment)
            ChangeRequest.objects.filter(
                questionnaire_id=cr.questionnaire_id, status=ChangeRequest.PENDING
            ).update(status=ChangeRequest.SUPERSEDED, modified_date=now())
        audit("approved", user, cr)
        return Response(serialize(cr, detail=True, user=request.user))

    @action(detail=True, methods=["post"])
    def reject(self, request, external_id=None):
        body = ReviewBody.model_validate(request.data)
        if not body.comment.strip():
            raise ValidationError("A comment is required to reject")
        with transaction.atomic():
            cr = self.locked_pending(request, external_id)
            if not AuthorizationController.call(
                "can_publish_questionnaire", request.user, cr.questionnaire
            ):
                raise PermissionDenied("Only a publisher can reject")
            self.finish(cr, request.user, ChangeRequest.REJECTED, body.comment)
        audit("rejected", request.user, cr)
        return Response(serialize(cr, detail=True, user=request.user))

    @action(detail=True, methods=["post"])
    def withdraw(self, request, external_id=None):
        with transaction.atomic():
            cr = self.locked_pending(request, external_id)
            if cr.requested_by_id != request.user.id:
                raise PermissionDenied("Only the requester can withdraw")
            cr.status = (
                ChangeRequest.WITHDRAWN
            )  # withdrawing is not a review: no reviewer
            cr.updated_by = request.user
            cr.save()
        audit("withdrawn", request.user, cr)
        return Response(serialize(cr, detail=True, user=request.user))


class PublishViewSet(GenericViewSet):
    lookup_field = "external_id"
    lookup_value_regex = "[0-9a-f-]{36}"
    permission_classes = [IsAuthenticated]

    def get_exception_handler(self):
        return emr_exception_handler

    @action(detail=True, methods=["get"])
    def capabilities(self, request, external_id=None):
        """What the caller may do here, so the builder can pick Save / Submit / Publish."""
        qs = AuthorizationController.call(
            "get_filtered_questionnaires", Questionnaire.objects.all(), request.user
        )
        questionnaire = get_object_or_404(
            qs, external_id=external_id, latest_revision__isnull=True
        )
        governed = questionnaire.auth_context in GOVERNED_CONTEXTS
        return Response(
            {
                # Personal (and instance) forms are not governed: the builder keeps its Save.
                "governed": governed,
                "can_edit": governed and can_edit(request.user, questionnaire),
                "can_publish": governed
                and AuthorizationController.call(
                    "can_publish_questionnaire", request.user, questionnaire
                ),
            }
        )

    @action(detail=True, methods=["post"])
    def publish(self, request, external_id=None):
        """Make a draft live. Later edits to it go through change requests."""
        user = request.user
        with transaction.atomic():
            qs = AuthorizationController.call(
                "get_filtered_questionnaires",
                Questionnaire.objects.select_for_update(of=("self",)),
                user,
            )
            questionnaire = get_object_or_404(
                qs, external_id=external_id, latest_revision__isnull=True
            )
            if questionnaire.auth_context not in GOVERNED_CONTEXTS:
                raise ValidationError(
                    "Only facility and department questionnaires are published here"
                )
            if not AuthorizationController.call(
                "can_publish_questionnaire", user, questionnaire
            ):
                raise PermissionDenied("Only a publisher can publish")
            if questionnaire.status != "draft":
                raise ValidationError("Only a draft can be published")
            questionnaire.status = "active"
            questionnaire.updated_by = user
            questionnaire.save(update_fields=["status", "updated_by", "modified_date"])
            QuestionnairePublication.objects.create(
                questionnaire=questionnaire,
                facility=questionnaire.facility,
                published_by=user,
                revision=questionnaire.internal_revision,
                created_by=user,
                updated_by=user,
            )
        logger.info(
            "questionnaire published: user=%s questionnaire=%s revision=%s",
            user.external_id,
            questionnaire.external_id,
            questionnaire.internal_revision,
        )
        if settings.AUDIT_LOG_ENABLED:
            logging.getLogger("audit_log").info(
                "questionnaire published: user=%s questionnaire=%s",
                user.external_id,
                questionnaire.external_id,
            )
        return Response({"id": str(questionnaire.external_id), "status": "active"})
