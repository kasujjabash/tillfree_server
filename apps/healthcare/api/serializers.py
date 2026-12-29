from typing import Any, ClassVar

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.access.public import Membership
from apps.organisations.public import Branch
from common.api.fields import TenantRelatedField
from common.validators import validate_e164_phone

from ..models import (
    Appointment,
    CareAssignment,
    Consent,
    ConsentForm,
    Patient,
    PatientAccessLog,
    PatientDocument,
)
from ..services import paperwork
from ..services.consent import current_consent
from ..services.directory import STATUSES, under_home_care


def _text(max_length: int, **kwargs: Any) -> serializers.CharField:
    return serializers.CharField(max_length=max_length, required=False, allow_blank=True, **kwargs)


# ------------------------------------------------------------------ consent
class ConsentFormSerializer(serializers.ModelSerializer[ConsentForm]):
    class Meta:
        model = ConsentForm
        fields = ("id", "version", "title", "body", "created_at")
        read_only_fields = ("id", "version", "created_at")


class ConsentInputSerializer(serializers.Serializer[Any]):
    form = TenantRelatedField(ConsentForm)
    granted = serializers.BooleanField()
    method = serializers.ChoiceField(choices=Consent.Method.choices)
    given_by = serializers.ChoiceField(
        choices=Consent.GivenBy.choices, default=Consent.GivenBy.PATIENT
    )
    guardian_name = _text(200)


class ConsentSerializer(serializers.ModelSerializer[Consent]):
    form_version = serializers.IntegerField(source="form.version", read_only=True)
    guardian_name = serializers.CharField(read_only=True)

    class Meta:
        model = Consent
        fields = (
            "id",
            "form",
            "form_version",
            "granted",
            "method",
            "given_by",
            "guardian_name",
            "recorded_by",
            "created_at",
        )
        read_only_fields = fields


# ------------------------------------------------------------------ patients
class PatientListSerializer(serializers.ModelSerializer[Patient]):
    """The directory shows identity and contacts, never clinical information."""

    phone = serializers.CharField(read_only=True)
    email = serializers.CharField(read_only=True)
    next_of_kin_name = serializers.CharField(read_only=True)
    home_care = serializers.BooleanField(read_only=True)
    last_visit_at = serializers.DateTimeField(read_only=True, allow_null=True)

    class Meta:
        model = Patient
        fields = (
            "id",
            "number",
            "full_name",
            "sex",
            "date_of_birth",
            "birth_year",
            "branch",
            "status",
            "phone",
            "email",
            "next_of_kin_name",
            "home_care",
            "last_visit_at",
            "created_at",
        )
        read_only_fields = fields


class PatientSerializer(serializers.ModelSerializer[Patient]):
    """Pass ``context={"clinical": True}`` only for someone who may read ``allergies``."""

    branch = TenantRelatedField(Branch)
    phone = _text(16, validators=[validate_e164_phone])
    email = serializers.EmailField(max_length=254, required=False, allow_blank=True)
    preferred_language = _text(60)
    nin = _text(30)
    address = _text(500)
    directions = _text(500)
    next_of_kin_name = _text(200)
    next_of_kin_relationship = _text(50)
    next_of_kin_phone = _text(16, validators=[validate_e164_phone])
    allergies = _text(2000)
    has_clinical_info = serializers.SerializerMethodField()
    home_care = serializers.SerializerMethodField()
    current_consent = serializers.SerializerMethodField()

    class Meta:
        model = Patient
        fields: tuple[str, ...] = (
            "id",
            "number",
            "full_name",
            "sex",
            "date_of_birth",
            "birth_year",
            "branch",
            "status",
            "phone",
            "email",
            "preferred_language",
            "nin",
            "address",
            "directions",
            "next_of_kin_name",
            "next_of_kin_relationship",
            "next_of_kin_phone",
            "allergies",
            "has_clinical_info",
            "home_care",
            "current_consent",
            "created_at",
            "updated_at",
        )
        read_only_fields: tuple[str, ...] = ("id", "number", "created_at", "updated_at")
        validators: ClassVar[list[Any]] = []  # rules live in the service

    def get_has_clinical_info(self, patient: Patient) -> bool:
        return bool(patient.allergies)

    def get_home_care(self, patient: Patient) -> bool:
        return under_home_care(patient)

    def to_representation(self, instance: Patient) -> dict[str, Any]:
        body: dict[str, Any] = super().to_representation(instance)
        if not self.context.get("clinical"):
            body["allergies"] = None
        return body

    @extend_schema_field(ConsentSerializer(allow_null=True))
    def get_current_consent(self, patient: Patient) -> Any:
        consent = current_consent(patient.id)
        return ConsentSerializer(consent).data if consent else None


class PatientRegistrationSerializer(PatientSerializer):
    consent = ConsentInputSerializer(write_only=True)
    client_reference = serializers.UUIDField(required=False, write_only=True)

    class Meta(PatientSerializer.Meta):
        fields = (*PatientSerializer.Meta.fields, "consent", "client_reference")
        read_only_fields = (*PatientSerializer.Meta.read_only_fields, "status")


class PatientSearchSerializer(serializers.Serializer[Any]):
    query = serializers.CharField(required=False, min_length=2, max_length=100)
    phone = serializers.CharField(required=False, max_length=16, validators=[validate_e164_phone])
    nin = serializers.CharField(required=False, max_length=30)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if not attrs:
            raise serializers.ValidationError("Send a query, phone or nin.", code="required")
        return attrs


class PatientFilterSerializer(serializers.Serializer[Any]):
    status = serializers.ChoiceField(choices=STATUSES, required=False)
    branch = serializers.UUIDField(required=False)
    sex = serializers.ChoiceField(choices=Patient.Sex.choices, required=False)
    registered_from = serializers.DateField(required=False)
    registered_to = serializers.DateField(required=False)


class PatientCountsSerializer(serializers.Serializer[Any]):
    all = serializers.IntegerField()
    active = serializers.IntegerField()
    home_care = serializers.IntegerField()
    inactive = serializers.IntegerField()


class PatientExportSerializer(serializers.Serializer[Any]):
    ids = serializers.ListField(
        child=serializers.UUIDField(),
        max_length=100,
        required=False,
        help_text="Only these patients; without it, everyone matching the filters.",
    )


class PatientFileSerializer(serializers.Serializer[Any]):
    name = serializers.CharField()
    content = serializers.CharField()


class ActivitySerializer(serializers.Serializer[Any]):
    kind = serializers.CharField()
    at = serializers.DateTimeField()
    by = serializers.CharField()
    detail = serializers.CharField()


class DocumentUploadSerializer(serializers.Serializer[Any]):
    file = serializers.FileField()


class DocumentSerializer(serializers.ModelSerializer[PatientDocument]):
    name = serializers.CharField(source="file.original_name", read_only=True)
    content_type = serializers.CharField(source="file.content_type", read_only=True)
    size_bytes = serializers.IntegerField(source="file.size_bytes", read_only=True)
    added_by = serializers.CharField(
        source="file.uploaded_by.full_name", read_only=True, default=""
    )
    can_open = serializers.SerializerMethodField()

    class Meta:
        model = PatientDocument
        fields = (
            "id",
            "name",
            "content_type",
            "size_bytes",
            "added_by",
            "can_open",
            "created_at",
        )
        read_only_fields = fields

    def get_can_open(self, document: PatientDocument) -> bool:
        return paperwork.can_open(self.context["ctx"], document)


class DraftSerializer(serializers.Serializer[Any]):
    answers = serializers.DictField(child=serializers.CharField(allow_blank=True, max_length=5000))
    saved_at = serializers.DateTimeField(read_only=True)


class SensitiveFlagsSerializer(serializers.Serializer[Any]):
    sensitive_flags = serializers.ListField(
        child=serializers.ChoiceField(choices=Patient.SensitiveFlag.choices), max_length=10
    )


class CareAssignmentSerializer(serializers.ModelSerializer[CareAssignment]):
    staff = TenantRelatedField(Membership)
    staff_name = serializers.CharField(source="staff.user.full_name", read_only=True)

    class Meta:
        model = CareAssignment
        fields = ("id", "staff", "staff_name", "active_until", "created_at")
        read_only_fields = ("id", "created_at")


class AccessLogSerializer(serializers.ModelSerializer[PatientAccessLog]):
    user_name = serializers.CharField(source="user.full_name", read_only=True)

    class Meta:
        model = PatientAccessLog
        fields = ("id", "user", "user_name", "resource", "action", "ip_address", "at")
        read_only_fields = fields


# ------------------------------------------------------------------ appointments
class AppointmentListSerializer(serializers.ModelSerializer[Appointment]):
    patient_name = serializers.CharField(source="patient.full_name", read_only=True)
    patient_number = serializers.CharField(source="patient.number", read_only=True)
    staff_name = serializers.CharField(
        source="staff.user.full_name", read_only=True, allow_null=True, default=None
    )

    class Meta:
        model = Appointment
        fields: tuple[str, ...] = (
            "id",
            "patient",
            "patient_name",
            "patient_number",
            "branch",
            "staff",
            "staff_name",
            "kind",
            "status",
            "starts_at",
            "ends_at",
        )
        read_only_fields: tuple[str, ...] = fields


class AppointmentSerializer(AppointmentListSerializer):
    reason = serializers.CharField(read_only=True)
    cancellation_reason = serializers.CharField(read_only=True)

    class Meta(AppointmentListSerializer.Meta):
        fields = (
            *AppointmentListSerializer.Meta.fields,
            "reason",
            "cancellation_reason",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields


class AppointmentUpdateSerializer(serializers.Serializer[Any]):
    branch = TenantRelatedField(Branch)
    staff = TenantRelatedField(Membership, required=False, allow_null=True)
    kind = serializers.ChoiceField(choices=Appointment.Kind.choices)
    starts_at = serializers.DateTimeField()
    ends_at = serializers.DateTimeField()
    reason = _text(1000)


class AppointmentBookingSerializer(AppointmentUpdateSerializer):
    # A plain id: the view looks it up among the patients the caller may see.
    patient = serializers.UUIDField()
    client_reference = serializers.UUIDField(required=False)


class CancelSerializer(serializers.Serializer[Any]):
    reason = _text(1000)


class AppointmentQuerySerializer(serializers.Serializer[Any]):
    start = serializers.DateTimeField(
        required=False, help_text="Needed unless you ask for one patient."
    )
    end = serializers.DateTimeField(required=False)
    branch = serializers.UUIDField(required=False)
    staff = serializers.UUIDField(required=False)
    patient = serializers.UUIDField(required=False)
    status = serializers.ChoiceField(choices=Appointment.Status.choices, required=False)

    MAX_DAYS = 62

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if "start" not in attrs or "end" not in attrs:
            if attrs.get("patient") and "start" not in attrs and "end" not in attrs:
                return attrs
            raise serializers.ValidationError(
                {"start": "Send a start and an end."}, code="required"
            )
        if not 0 < (attrs["end"] - attrs["start"]).total_seconds() <= self.MAX_DAYS * 86400:
            raise serializers.ValidationError(
                {"end": f"Choose a period of at most {self.MAX_DAYS} days."}, code="invalid_period"
            )
        return attrs
