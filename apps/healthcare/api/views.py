"""Patient and appointment endpoints.

Every query starts from ``policy``, so a patient the caller may not see is a 404. Every
response that shows patient data writes to the patient access log. Search terms travel in
the request body: names, phones and NINs must not appear in URLs.
"""

from typing import Any, ClassVar

from django.db.models import QuerySet
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response

from apps.access.public import AnyBranch, TenantAPIMixin, authorize
from common.api.pagination import DefaultCursorPagination, SmallListPagination
from common.exceptions import NotFoundError

from .. import permissions as perms
from ..models import Appointment, ConsentForm, Patient, PatientAccessLog
from ..policy import visible_appointments, visible_patients
from ..services import access_log, appointments, care, consent, patients
from .base import UUID_LOOKUP, PatientDataMixin, branch_id_of
from .serializers import (
    AccessLogSerializer,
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
    """The organisation's consent wording, newest version first. Publishing never changes an
    earlier version."""

    queryset = ConsentForm.objects.none()  # schema introspection
    serializer_class = ConsentFormSerializer
    pagination_class = SmallListPagination
    filter_backends = ()
    required_permissions: ClassVar[dict[str, Any]] = {
        "list": AnyBranch(perms.CONSENT_FORM_VIEW),
        "create": perms.CONSENT_FORM_MANAGE,
    }

    def get_queryset(self) -> QuerySet[ConsentForm]:
        return consent.list_forms()

    @extend_schema(request=ConsentFormSerializer, responses={201: ConsentFormSerializer})
    def create(self, request: Request) -> Response:
        form = consent.publish_form(self.ctx, **_valid(ConsentFormSerializer(data=request.data)))
        return Response(ConsentFormSerializer(form).data, status=status.HTTP_201_CREATED)


class PatientViewSet(PatientDataMixin, viewsets.GenericViewSet[Patient]):
    queryset = Patient.objects.none()  # schema introspection
    filter_backends = ()
    serializer_class = PatientSerializer
    pagination_class = DefaultCursorPagination
    required_permissions: ClassVar[dict[str, Any]] = {
        "list": AnyBranch(perms.PATIENT_VIEW),
        "search": AnyBranch(perms.PATIENT_VIEW),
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

    # -------------------------------------------------------------- patients
    @extend_schema(responses=PatientListSerializer(many=True))
    def list(self, request: Request) -> Response:
        """Patients you may see, most recently registered first."""
        return self._patient_page(patients.list_patients(self.ctx))

    @extend_schema(request=PatientSearchSerializer, responses=PatientListSerializer(many=True))
    @action(detail=False, methods=["post"])
    def search(self, request: Request) -> Response:
        """Find patients by part of their name, or by exact patient number, phone or NIN.
        For the next page, send the same body to the ``next`` address."""
        terms = _valid(PatientSearchSerializer(data=request.data))
        return self._patient_page(patients.search_patients(self.ctx, **terms))

    @extend_schema(responses=PatientSerializer)
    def retrieve(self, request: Request, pk: str) -> Response:
        patient = self._patient()
        self._log(patient, "patient", VIEW)
        return Response(PatientSerializer(patient).data)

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
            PatientSerializer(patient).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @extend_schema(request=PatientSerializer, responses=PatientSerializer)
    def partial_update(self, request: Request, pk: str) -> Response:
        patient = self._patient(perms.PATIENT_UPDATE)
        data = _valid(PatientSerializer(patient, data=request.data, partial=True))
        authorize(self.ctx, perms.PATIENT_UPDATE, branch_id=branch_id_of(data, patient.branch_id))
        patient = patients.update_patient(self.ctx, patient, data)
        self._log(patient, "patient", UPDATE)
        return Response(PatientSerializer(patient).data)

    # -------------------------------------------------------------- consent
    @extend_schema(responses=ConsentSerializer(many=True))
    @action(detail=True, methods=["get"])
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
    @action(detail=True, methods=["get"], url_path="care-team")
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
    @action(detail=True, methods=["get"], url_path="access-log")
    def access_log(self, request: Request, pk: str) -> Response:
        """Who saw or changed this patient's data, newest first."""
        patient = self._patient(perms.ACCESS_LOG_VIEW)
        entries = access_log.access_log(patient, action=request.query_params.get("action"))
        page = self._page_of(entries)
        body = AccessLogSerializer(page, many=True).data
        self._log(patient, "access_log", VIEW)
        return self.get_paginated_response(body)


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
        """Appointments in a period of at most 62 days, earliest first."""
        params = _valid(AppointmentQuerySerializer(data=request.query_params))
        start, end = params.pop("start"), params.pop("end")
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
