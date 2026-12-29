from django.urls import path
from rest_framework.routers import SimpleRouter

from .views import FileViewSet, OrganisationLogoView

router = SimpleRouter()
router.register("files", FileViewSet, basename="file")
urlpatterns = [
    path("organisations/current/logo/", OrganisationLogoView.as_view(), name="organisation-logo"),
    *router.urls,
]
