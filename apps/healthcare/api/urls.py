from django.urls import path
from rest_framework.routers import SimpleRouter

from .overview import OverviewView
from .views import AppointmentViewSet, ConsentFormViewSet, PatientDraftView, PatientViewSet

router = SimpleRouter()
router.register("consent-forms", ConsentFormViewSet, basename="consent-form")
router.register("patients", PatientViewSet, basename="patient")
router.register("appointments", AppointmentViewSet, basename="appointment")
urlpatterns = [
    path("healthcare/overview/", OverviewView.as_view(), name="healthcare-overview"),
    path("patient-draft/", PatientDraftView.as_view(), name="patient-draft"),
    *router.urls,
]
