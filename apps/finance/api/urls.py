from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register("reports/exports", views.ExportViewSet, basename="report-export")

urlpatterns = [
    path("reports/sales/", views.SalesReportView.as_view(), name="report-sales"),
    path("reports/top-products/", views.TopProductsView.as_view(), name="report-top-products"),
    *router.urls,
]
