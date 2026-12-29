"""A patient's documents, and the unfinished registration a member can come back to."""

import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.access.public import AccessContext, holds
from apps.audit.public import record
from apps.documents.public import delete_file, read_file, store_clinical_file
from common.exceptions import BusinessRuleViolation, NotFoundError, PermissionDeniedError

from ..models import Patient, PatientDocument, PatientDraft
from ..permissions import CLINICAL_INFO_VIEW

MAX_DOCUMENTS = 50
DRAFT_LIFETIME = timedelta(days=7)
DRAFT_MAX_CHARS = 20_000


# ------------------------------------------------------------------ documents
def list_documents(patient: Patient) -> QuerySet[PatientDocument]:
    return patient.documents.select_related("file__uploaded_by").order_by("-id")


def can_open(ctx: AccessContext, document: PatientDocument) -> bool:
    """Letters and results are clinical: whoever added one, or clinical staff."""
    return document.file.uploaded_by_id == ctx.user_id or holds(
        ctx, CLINICAL_INFO_VIEW, branch_id=document.patient.branch_id
    )


def get_document(patient: Patient, document_id: UUID | str) -> PatientDocument:
    document = list_documents(patient).filter(pk=document_id).first()
    if document is None:
        raise NotFoundError(_("Document not found."))
    return document


@transaction.atomic
def add_document(ctx: AccessContext, patient: Patient, *, name: str, data: bytes) -> Any:
    Patient.objects.select_for_update().only("id").get(pk=patient.pk)
    if patient.documents.count() >= MAX_DOCUMENTS:
        raise BusinessRuleViolation(
            _("This patient already has the most documents allowed."), code="too_many_documents"
        )
    file = store_clinical_file(
        user=ctx.user, name=name, data=data, purpose="healthcare.patient_document"
    )
    document = PatientDocument.objects.create(patient=patient, file=file)
    _record(ctx, document, "healthcare.document_added")
    return document


def open_document(ctx: AccessContext, document: PatientDocument) -> Iterator[bytes]:
    if not can_open(ctx, document):
        raise PermissionDeniedError(_("Only clinical staff can open this document."))
    _record(ctx, document, "healthcare.document_opened")
    return read_file(document.file)


@transaction.atomic
def remove_document(ctx: AccessContext, document: PatientDocument) -> None:
    if not can_open(ctx, document):
        raise PermissionDeniedError(_("Only clinical staff can remove this document."))
    _record(ctx, document, "healthcare.document_removed")
    file = document.file
    document.delete()
    delete_file(file, user=ctx.user)


def _record(ctx: AccessContext, document: PatientDocument, action: str) -> None:
    record(
        action,
        organisation_id=ctx.organisation_id,
        actor_id=ctx.user_id,
        resource_type="patient",
        resource_id=document.patient_id,
        metadata={"document_id": str(document.id)},
    )


# ------------------------------------------------------------------ draft
def get_draft(ctx: AccessContext) -> dict[str, Any] | None:
    draft = PatientDraft.objects.filter(user=ctx.user).first()
    if draft is None:
        return None
    if draft.updated_at < timezone.now() - DRAFT_LIFETIME:
        draft.delete()
        return None
    return {"answers": json.loads(draft.data or "{}"), "saved_at": draft.updated_at}


def save_draft(ctx: AccessContext, answers: dict[str, str]) -> dict[str, Any]:
    text = json.dumps(answers)
    if len(text) > DRAFT_MAX_CHARS:
        raise BusinessRuleViolation(_("This draft is too long."), code="draft_too_long")
    draft, _created = PatientDraft.objects.update_or_create(user=ctx.user, defaults={"data": text})
    return {"answers": answers, "saved_at": draft.updated_at}


def delete_draft(ctx: AccessContext) -> None:
    PatientDraft.objects.filter(user=ctx.user).delete()
