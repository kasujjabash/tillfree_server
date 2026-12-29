"""Patient and appointment endpoints.

Every query starts from ``policy``, so a patient the caller may not see is a 404. Every
response that shows patient data writes to the patient access log. Search terms travel in
the request body: names, phones and NINs must not appear in URLs.
"""

from typing import Any, ClassVar

from django.db.models import QuerySet
from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response

from apps.access.public import (
    AnyBranch,
    TenantAPIMixin,
    TenantAPIView,
    authorize,
    holds,
    permitted_branch_ids,
)
from apps.documents.public import check_file_size, storage_used_bytes
from apps.subscriptions.public import ensure_within_limit
from common.api.pagination import DefaultCursorPagination, SmallListPagination
from common.exceptions import NotFoundError

from .. import permissions as perms
from ..models import Appointment, ConsentForm, Patient, PatientAccessLog
from ..policy import visible_appointments, visible_patients
from ..services import (
    access_log,
    activity,
    appointments,
    care,
    consent,
    directory,
    paperwork,
    patients,
)
from .base import UUID_LOOKUP, PatientDataMixin, branch_id_of
from .serializers import (
    AccessLogSerializer,
    ActivitySerializer,
    AppointmentBookingSerializer,
    AppointmentListSerializer,
    AppointmentQuerySerializer,
    AppointmentSerializer,
    AppointmentUpdateSerializer,
    CancelSerializer,
    CareAssignmentSerializer,
    ConsentFormSerializer,
    ConsentInputSerializer,
    ConsentSerializer,
    DocumentSerializer,
    DocumentUploadSerializer,
    DraftSerializer,
    PatientCountsSerializer,
    PatientExportSerializer,
    PatientFileSerializer,
    PatientFilterSerializer,
    PatientListSerializer,
    PatientRegistrationSerializer,
    PatientSearchSerializer,
    PatientSerializer,
    SensitiveFlagsSerializer,
)

LIST, VIEW, UPDATE = access_log.Action.LIST, access_log.Action.VIEW, access_log.Action.UPDATE


def _valid(serializer: Any) -> dict[str, Any]:
    serializer.is_valid(raise_exception=True)
    return dict(serializer.validated_data)


class ConsentFormViewSet(
    TenantAPIMixin, mixins.ListModelMixin, viewsets.GenericViewSet[ConsentForm]
):
    """The organisation's consent wording, newest version first. It starts with standard
    wording; publishing adds a version and never changes an earlier one."""

    queryset = ConsentForm.objects.none()  # schema introspection
    serializer_class = ConsentFormSerializer
    pagination_class = SmallListPagination
    filter_backends = ()
    required_permissions: ClassVar[dict[str, Any]] = {
        "list": AnyBranch(perms.CONSENT_FORM_VIEW),
        "create": perms.CONSENT_FORM_MANAGE,
    }

    def get_queryset(self) -> QuerySet[ConsentForm]:
        consent.ensure_form(self.ctx)
        return consent.list_forms()

    @extend_schema(request=ConsentFormSerializer, responses={201: ConsentFormSerializer})
    def create(self, request: Request) -> Response:
        form = consent.publish_form(self.ctx, **_valid(ConsentFormSerializer(data=request.data)))
        return Response(ConsentFormSerializer(form).data, status=status.HTTP_201_CREATED)


class PatientPagination(SmallListPagination):
    """Numbered pages with a total, as the directory shows them."""

    page_size = 25
    max_page_size = 100


class PatientViewSet(PatientDataMixin, viewsets.GenericViewSet[Patient]):
    queryset = Patient.objects.none()  # schema introspection
    filter_backends = ()
    serializer_class = PatientSerializer
    pagination_class = PatientPagination
    parser_classes = (JSONParser, MultiPartParser)
    required_permissions: ClassVar[dict[str, Any]] = {
        "list": AnyBranch(perms.PATIENT_VIEW),
        "search": AnyBranch(perms.PATIENT_VIEW),
        "counts": AnyBranch(perms.PATIENT_VIEW),
        "export": AnyBranch(perms.PATIENT_EXPORT),
        "activity": AnyBranch(perms.PATIENT_VIEW),
        "documents": AnyBranch(perms.PATIENT_VIEW),
        "add_document": AnyBranch(perms.PATIENT_UPDATE),
        "open_document": AnyBranch(perms.PATIENT_VIEW),
        "remove_document": AnyBranch(perms.PATIENT_UPDATE),
        "retrieve": AnyBranch(perms.PATIENT_VIEW),
        "create": AnyBranch(perms.PATIENT_REGISTER),
        "partial_update": AnyBranch(perms.PATIENT_UPDATE),
        "consents": AnyBranch(perms.PATIENT_VIEW),
        "record_consent": AnyBranch(perms.PATIENT_UPDATE),
        "sensitive_flags": AnyBranch(perms.FLAGS_VIEW),
        "set_sensitive_flags": AnyBranch(perms.FLAGS_MANAGE),
        "care_team": AnyBranch(perms.PATIENT_VIEW),
        "assign_staff": AnyBranch(perms.CARE_TEAM_MANAGE),
        "end_care": AnyBranch(perms.CARE_TEAM_MANAGE),
        "access_log": AnyBranch(perms.ACCESS_LOG_VIEW),
    }

    def get_queryset(self) -> QuerySet[Patient]:
        return visible_patients(self.ctx)

    # -------------------------------------------------------------- helpers
    def _patient(self, permission: str | None = None) -> Patient:
        """The patient if visible (else 404), with ``permission`` held at their branch."""
        patient = self.get_object()
        if permission:
            authorize(self.ctx, permission, branch_id=patient.branch_id)
        return patient

    def _log(self, patient: Patient, resource: str, action: str) -> None:
        access_log.log_access(self.ctx, [patient.id], resource=resource, action=action)

    def _page_of(self, queryset: Any) -> Any:
        return self.paginate_queryset(queryset)

    def _patient_page(self, queryset: QuerySet[Patient]) -> Response:
        page = self.paginate_queryset(queryset) or []
        access_log.log_access(self.ctx, [p.id for p in page], resource="patient", action=LIST)
        return self.get_paginated_response(PatientListSerializer(page, many=True).data)

    def _filtered(self, queryset: QuerySet[Patient]) -> QuerySet[Patient]:
        filters = _valid(PatientFilterSerializer(data=self.request.query_params))
        return directory.filter_directory(self.ctx, queryset, **filters)

    def _record(self, patient: Patient) -> dict[str, Any]:
        """The record as this member may see it."""
        clinical = holds(self.ctx, perms.CLINICAL_INFO_VIEW, branch_id=patient.branch_id)
        return dict(PatientSerializer(patient, context={"clinical": clinical}).data)

    # -------------------------------------------------------------- patients
    @extend_schema(parameters=[PatientFilterSerializer], responses=PatientListSerializer(many=True))
    def list(self, request: Request) -> Response:
        """Patients you may see, most recently registered first."""
        return self._patient_page(self._filtered(patients.list_patients(self.ctx)))

    @extend_schema(parameters=[OpenApiParameter("branch", str)], responses=PatientCountsSerializer)
    @action(detail=False, methods=["get"])
    def counts(self, request: Request) -> Response:
        """How many patients each directory tab holds."""
        filters = _valid(PatientFilterSerializer(data=request.query_params))
        visible = self.get_queryset()
        if branch := filters.get("branch"):
            visible = visible.filter(branch_id=branch)
        return Response(PatientCountsSerializer(directory.counts(visible)).data)

    @extend_schema(
        parameters=[PatientFilterSerializer],
        request=PatientExportSerializer,
        responses=PatientFileSerializer,
    )
    @action(detail=False, methods=["post"])
    def export(self, request: Request) -> Response:
        """The directory as CSV text. Every patient in it gets an access log entry."""
        chosen = _valid(PatientExportSerializer(data=request.data)).get("ids")
        rows = self._filtered(patients.list_patients(self.ctx))
        allowed = permitted_branch_ids(self.ctx, perms.PATIENT_EXPORT)
        if allowed is not None:
            rows = rows.filter(branch_id__in=allowed)
        if chosen is not None:
            rows = rows.filter(pk__in=chosen)
        name, content = directory.export(self.ctx, rows)
        return Response({"name": name, "content": content})

    @extend_schema(
        parameters=[PatientFilterSerializer],
        request=PatientSearchSerializer,
        responses=PatientListSerializer(many=True),
    )
    @action(detail=False, methods=["post"])
    def search(self, request: Request) -> Response:
        """Find patients by part of their name, or by exact patient number, phone or NIN.
        For the next page, send the same body to the ``next`` address."""
        terms = _valid(PatientSearchSerializer(data=request.data))
        return self._patient_page(self._filtered(patients.search_patients(self.ctx, **terms)))

    @extend_schema(responses=PatientSerializer)
    def retrieve(self, request: Request, pk: str) -> Response:
        patient = self._patient()
        self._log(patient, "patient", VIEW)
        return Response(self._record(patient))

    @extend_schema(request=PatientRegistrationSerializer, responses={201: PatientSerializer})
    def create(self, request: Request) -> Response:
        """Register a patient with their consent. Safe to repeat with the same
        ``client_reference``: a repeat answers 200 with the original patient."""
        data = _valid(PatientRegistrationSerializer(data=request.data))
        authorize(self.ctx, perms.PATIENT_REGISTER, branch_id=data["branch"].id)
        patient, created = patients.register_patient(
            self.ctx,
            consent=data.pop("consent"),
            client_reference=data.pop("client_reference", None),
            data=data,
        )
        self._log(patient, "patient", UPDATE if created else VIEW)
        return Response(
            self._record(patient),
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @extend_schema(request=PatientSerializer, responses=PatientSerializer)
    def partial_update(self, request: Request, pk: str) -> Response:
        patient = self._patient(perms.PATIENT_UPDATE)
        data = _valid(PatientSerializer(patient, data=request.data, partial=True))
        authorize(self.ctx, perms.PATIENT_UPDATE, branch_id=branch_id_of(data, patient.branch_id))
        patient = patients.update_patient(self.ctx, patient, data)
        self._log(patient, "patient", UPDATE)
        return Response(self._record(patient))

    @extend_schema(responses=ActivitySerializer(many=True))
    @action(detail=True, methods=["get"], pagination_class=None)
    def activity(self, request: Request, pk: str) -> Response:
        """The latest events, newest first, without clinical content."""
        patient = self._patient()
        entries = activity.activity(self.ctx, patient)
        self._log(patient, "activity", VIEW)
        return Response(ActivitySerializer(entries, many=True).data)

    # -------------------------------------------------------------- documents
    @extend_schema(responses=DocumentSerializer(many=True))
    @action(detail=True, methods=["get"], pagination_class=None)
    def documents(self, request: Request, pk: str) -> Response:
        """Names only; ``can_open`` says whether you may read one."""
        patient = self._patient()
        rows = paperwork.list_documents(patient)
        self._log(patient, "documents", VIEW)
        return Response(DocumentSerializer(rows, many=True, context={"ctx": self.ctx}).data)

    @extend_schema(
        request={"multipart/form-data": DocumentUploadSerializer},
        responses={201: DocumentSerializer},
    )
    @documents.mapping.post
    def add_document(self, request: Request, pk: str) -> Response:
        """A PDF, JPEG, PNG or WebP of at most 10 MB, checked before it is kept."""
        patient = self._patient(perms.PATIENT_UPDATE)
        upload = _valid(DocumentUploadSerializer(data=request.data))["file"]
        check_file_size(upload.size)
        ensure_within_limit(
            self.ctx.entitlements,
            "storage_bytes",
            current=storage_used_bytes(),
            adding=upload.size,
        )
        document = paperwork.add_document(self.ctx, patient, name=upload.name, data=upload.read())
        self._log(patient, "documents", UPDATE)
        return Response(
            DocumentSerializer(document, context={"ctx": self.ctx}).data,
            status=status.HTTP_201_CREATED,
        )

    @extend_schema(responses={(200, "application/octet-stream"): OpenApiTypes.BINARY})
    @action(
        detail=True,
        methods=["get"],
        url_path=rf"documents/(?P<document_id>{UUID_LOOKUP})",
    )
    def open_document(self, request: Request, pk: str, document_id: str) -> Any:
        patient = self._patient()
        document = paperwork.get_document(patient, document_id)
        chunks = paperwork.open_document(self.ctx, document)
        self._log(patient, "document", VIEW)
        response = HttpResponse(b"".join(chunks), content_type=document.file.content_type)
        response["Content-Disposition"] = "attachment"
        response["X-Content-Type-Options"] = "nosniff"
        return response

    @extend_schema(responses={204: None})
    @open_document.mapping.delete
    def remove_document(self, request: Request, pk: str, document_id: str) -> Response:
        patient = self._patient(perms.PATIENT_UPDATE)
        paperwork.remove_document(self.ctx, paperwork.get_document(patient, document_id))
        self._log(patient, "documents", UPDATE)
        return Response(status=status.HTTP_204_NO_CONTENT)

    # -------------------------------------------------------------- consent
    @extend_schema(responses=ConsentSerializer(many=True))
    @action(detail=True, methods=["get"], pagination_class=DefaultCursorPagination)
    def consents(self, request: Request, pk: str) -> Response:
        """Every consent decision, newest first."""
        patient = self._patient()
        page = self._page_of(consent.list_consents(patient))
        self._log(patient, "consent", VIEW)
        return self.get_paginated_response(ConsentSerializer(page, many=True).data)

    @extend_schema(request=ConsentInputSerializer, responses={201: ConsentSerializer})
    @consents.mapping.post
    def record_consent(self, request: Request, pk: str) -> Response:
        """Record that consent was given again or withdrawn (``granted: false``)."""
        patient = self._patient(perms.PATIENT_UPDATE)
        decision = consent.record_consent(
            self.ctx, patient, _valid(ConsentInputSerializer(data=request.data))
        )
        self._log(patient, "consent", UPDATE)
        return Response(ConsentSerializer(decision).data, status=status.HTTP_201_CREATED)

    # -------------------------------------------------------------- sensitive flags
    @extend_schema(responses=SensitiveFlagsSerializer)
    @action(detail=True, methods=["get"], url_path="sensitive-flags")
    def sensitive_flags(self, request: Request, pk: str) -> Response:
        patient = self._patient(perms.FLAGS_VIEW)
        self._log(patient, "sensitive_flags", VIEW)
        return Response(SensitiveFlagsSerializer(patient).data)

    @extend_schema(request=SensitiveFlagsSerializer, responses=SensitiveFlagsSerializer)
    @sensitive_flags.mapping.put
    def set_sensitive_flags(self, request: Request, pk: str) -> Response:
        patient = self._patient(perms.FLAGS_MANAGE)
        flags = _valid(SensitiveFlagsSerializer(data=request.data))["sensitive_flags"]
        patient = patients.set_sensitive_flags(self.ctx, patient, flags)
        self._log(patient, "sensitive_flags", UPDATE)
        return Response(SensitiveFlagsSerializer(patient).data)

    # -------------------------------------------------------------- care team
    @extend_schema(responses=CareAssignmentSerializer(many=True))
    @action(
        detail=True,
        methods=["get"],
        url_path="care-team",
        pagination_class=DefaultCursorPagination,
    )
    def care_team(self, request: Request, pk: str) -> Response:
        """Staff currently assigned to the patient."""
        patient = self._patient()
        page = self._page_of(care.care_team(patient))
        self._log(patient, "care_team", VIEW)
        return self.get_paginated_response(CareAssignmentSerializer(page, many=True).data)

    @extend_schema(request=CareAssignmentSerializer, responses={201: CareAssignmentSerializer})
    @care_team.mapping.post
    def assign_staff(self, request: Request, pk: str) -> Response:
        patient = self._patient(perms.CARE_TEAM_MANAGE)
        data = _valid(CareAssignmentSerializer(data=request.data))
        assignment = care.assign(self.ctx, patient, **data)
        self._log(patient, "care_team", UPDATE)
        return Response(CareAssignmentSerializer(assignment).data, status=status.HTTP_201_CREATED)

    @extend_schema(request=None, responses={204: None})
    @action(
        detail=True,
        methods=["post"],
        url_path=rf"care-team/(?P<assignment_id>{UUID_LOOKUP})/end",
    )
    def end_care(self, request: Request, pk: str, assignment_id: str) -> Response:
        patient = self._patient(perms.CARE_TEAM_MANAGE)
        care.end_assignment(self.ctx, patient, assignment_id)
        self._log(patient, "care_team", UPDATE)
        return Response(status=status.HTTP_204_NO_CONTENT)

    # -------------------------------------------------------------- access log
    @extend_schema(
        parameters=[OpenApiParameter("action", str, enum=PatientAccessLog.Action.values)],
        responses=AccessLogSerializer(many=True),
    )
    @action(
        detail=True,
        methods=["get"],
        url_path="access-log",
        pagination_class=DefaultCursorPagination,
    )
    def access_log(self, request: Request, pk: str) -> Response:
        """Who saw or changed this patient's data, newest first."""
        patient = self._patient(perms.ACCESS_LOG_VIEW)
        entries = access_log.access_log(patient, action=request.query_params.get("action"))
        page = self._page_of(entries)
        body = AccessLogSerializer(page, many=True).data
        self._log(patient, "access_log", VIEW)
        return self.get_paginated_response(body)


class PatientDraftView(TenantAPIView):
    """Your own unfinished registration, so that you can continue it later."""

    required_permissions: ClassVar[dict[str, Any]] = {
        method: AnyBranch(perms.PATIENT_REGISTER) for method in ("get", "put", "delete")
    }

    @extend_schema(responses={200: DraftSerializer, 204: None})
    def get(self, request: Request) -> Response:
        """204 when there is none."""
        draft = paperwork.get_draft(self.ctx)
        if draft is None:
            return Response(status=status.HTTP_204_NO_CONTENT)
        return self._answer(draft)

    @extend_schema(request=DraftSerializer, responses=DraftSerializer)
    def put(self, request: Request) -> Response:
        data = _valid(DraftSerializer(data=request.data))["answers"]
        return self._answer(paperwork.save_draft(self.ctx, data))

    @extend_schema(responses={204: None})
    def delete(self, request: Request) -> Response:
        paperwork.delete_draft(self.ctx)
        return Response(status=status.HTTP_204_NO_CONTENT)

    def _answer(self, draft: dict[str, Any]) -> Response:
        response = Response(DraftSerializer(draft).data)
        response["Cache-Control"] = "private, no-store"
        return response


class AppointmentPagination(DefaultCursorPagination):
    ordering = ("starts_at", "id")  # type: ignore[assignment]  # DRF accepts a tuple
    page_size = 100  # a week calendar in one request


class AppointmentViewSet(PatientDataMixin, viewsets.GenericViewSet[Appointment]):
    queryset = Appointment.objects.none()  # schema introspection
    filter_backends = ()
    serializer_class = AppointmentSerializer
    pagination_class = AppointmentPagination
    required_permissions: ClassVar[dict[str, Any]] = {
        "list": AnyBranch(perms.APPOINTMENT_VIEW),
        "retrieve": AnyBranch(perms.APPOINTMENT_VIEW),
        **{
            name: AnyBranch(perms.APPOINTMENT_MANAGE)
            for name in ("create", "partial_update", "confirm", "complete", "no_show", "cancel")
        },
    }

    def get_queryset(self) -> QuerySet[Appointment]:
        return visible_appointments(self.ctx).select_related("patient", "staff__user", "branch")

    def _log(self, appointment: Appointment, action: str) -> None:
        access_log.log_access(
            self.ctx, [appointment.patient_id], resource="appointment", action=action
        )

    def _manageable(self) -> Appointment:
        appointment = self.get_object()
        authorize(self.ctx, perms.APPOINTMENT_MANAGE, branch_id=appointment.branch_id)
        return appointment

    @extend_schema(
        parameters=[AppointmentQuerySerializer], responses=AppointmentListSerializer(many=True)
    )
    def list(self, request: Request) -> Response:
        """Appointments in a period of at most 62 days, or all of one patient's, earliest
        first."""
        params = _valid(AppointmentQuerySerializer(data=request.query_params))
        start, end = params.pop("start", None), params.pop("end", None)
        filters = {k if k == "status" else f"{k}_id": v for k, v in params.items()}
        page = (
            self.paginate_queryset(
                appointments.list_appointments(self.ctx, start=start, end=end, filters=filters)
            )
            or []
        )
        access_log.log_access(
            self.ctx, [a.patient_id for a in page], resource="appointment", action=LIST
        )
        return self.get_paginated_response(AppointmentListSerializer(page, many=True).data)

    @extend_schema(responses=AppointmentSerializer)
    def retrieve(self, request: Request, pk: str) -> Response:
        appointment = self.get_object()
        self._log(appointment, VIEW)
        return Response(AppointmentSerializer(appointment).data)

    @extend_schema(request=AppointmentBookingSerializer, responses={201: AppointmentSerializer})
    def create(self, request: Request) -> Response:
        """Book an appointment. Safe to repeat with the same ``client_reference``."""
        data = _valid(AppointmentBookingSerializer(data=request.data))
        authorize(self.ctx, perms.APPOINTMENT_MANAGE, branch_id=data["branch"].id)
        patient = visible_patients(self.ctx).filter(pk=data.pop("patient")).first()
        if patient is None:
            raise NotFoundError("Patient not found.")
        appointment, created = appointments.book(
            self.ctx,
            patient=patient,
            client_reference=data.pop("client_reference", None),
            data=data,
        )
        self._log(appointment, UPDATE if created else VIEW)
        return Response(
            AppointmentSerializer(appointment).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @extend_schema(request=AppointmentUpdateSerializer, responses=AppointmentSerializer)
    def partial_update(self, request: Request, pk: str) -> Response:
        """Move, reassign or edit an open appointment."""
        appointment = self._manageable()
        data = _valid(AppointmentUpdateSerializer(data=request.data, partial=True))
        authorize(
            self.ctx,
            perms.APPOINTMENT_MANAGE,
            branch_id=branch_id_of(data, appointment.branch_id),
        )
        appointment = appointments.update_appointment(self.ctx, appointment, data)
        self._log(appointment, UPDATE)
        return Response(AppointmentSerializer(appointment).data)

    def _change_status(self, name: str, reason: str = "") -> Response:
        appointment = appointments.change_status(self.ctx, self._manageable(), name, reason=reason)
        self._log(appointment, UPDATE)
        return Response(AppointmentSerializer(appointment).data)

    @extend_schema(request=None, responses=AppointmentSerializer)
    @action(detail=True, methods=["post"])
    def confirm(self, request: Request, pk: str) -> Response:
        return self._change_status("confirm")

    @extend_schema(request=None, responses=AppointmentSerializer)
    @action(detail=True, methods=["post"])
    def complete(self, request: Request, pk: str) -> Response:
        return self._change_status("complete")

    @extend_schema(request=None, responses=AppointmentSerializer)
    @action(detail=True, methods=["post"], url_path="no-show")
    def no_show(self, request: Request, pk: str) -> Response:
        return self._change_status("no_show")

    @extend_schema(request=CancelSerializer, responses=AppointmentSerializer)
    @action(detail=True, methods=["post"])
    def cancel(self, request: Request, pk: str) -> Response:
        data = _valid(CancelSerializer(data=request.data))
        return self._change_status("cancel", data.get("reason", ""))
