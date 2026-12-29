from rest_framework.routers import SimpleRouter

from .views import AppointmentViewSet, ConsentFormViewSet, PatientViewSet

router = SimpleRouter()
router.register("consent-forms", ConsentFormViewSet, basename="consent-form")
router.register("patients", PatientViewSet, basename="patient")
router.register("appointments", AppointmentViewSet, basename="appointment")
urlpatterns = router.urls
