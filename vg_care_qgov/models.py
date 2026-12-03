from django.db import models

from care.emr.models import EMRBaseModel


class QuestionnaireChangeRequest(EMRBaseModel):
    """An editor's proposed change to a live (active) questionnaire, awaiting a publisher.

    `questionnaire` is the live row; core updates it in place and keeps old revisions as
    separate rows, so the FK stays valid after an approval.
    """

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"
    SUPERSEDED = "superseded"
    STATUSES = (PENDING, APPROVED, REJECTED, WITHDRAWN, SUPERSEDED)

    questionnaire = models.ForeignKey(
        "emr.Questionnaire", on_delete=models.PROTECT, related_name="+"
    )
    facility = models.ForeignKey(
        "facility.Facility", on_delete=models.PROTECT, related_name="+"
    )
    # The full write payload, exactly what the builder would PUT.
    proposed = models.JSONField()
    # Questionnaire.internal_revision the change was based on.
    base_revision = models.IntegerField()
    status = models.CharField(
        max_length=16, choices=[(s, s) for s in STATUSES], default=PENDING
    )
    requested_by = models.ForeignKey(
        "users.User", on_delete=models.PROTECT, related_name="+"
    )
    reviewed_by = models.ForeignKey(
        "users.User", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    review_comment = models.TextField(blank=True, default="")
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["facility", "status", "-created_date"]),
            models.Index(fields=["questionnaire", "status"]),
            models.Index(fields=["requested_by", "status"]),
        ]


class QuestionnairePublication(EMRBaseModel):
    """Who published a draft, and when (`created_date`). Row per publish; append-only.

    Approved change requests are not recorded here: the approval on the change request is
    their publication record.
    """

    questionnaire = models.ForeignKey(
        "emr.Questionnaire", on_delete=models.PROTECT, related_name="+"
    )
    facility = models.ForeignKey(
        "facility.Facility", on_delete=models.PROTECT, related_name="+"
    )
    published_by = models.ForeignKey(
        "users.User", on_delete=models.PROTECT, related_name="+"
    )
    revision = models.IntegerField()
