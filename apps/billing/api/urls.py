from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register("invoices", views.InvoiceViewSet, basename="invoice")

urlpatterns = [
    path("sales/", views.CounterSaleView.as_view(), name="counter-sale"),
    path("payments/<uuid:payment_id>/", views.PaymentDetailView.as_view(), name="payment-detail"),
    path(
        "payments/callbacks/mtn-momo/<uuid:organisation_id>/<uuid:payment_id>/",
        views.MomoCallbackView.as_view(),
        name="momo-callback",
    ),
    path("billing/settings/", views.BillingSettingsView.as_view(), name="billing-settings"),
    path(
        "billing/payment-providers/mtn-momo/", views.MomoAccountView.as_view(), name="billing-momo"
    ),
    *router.urls,
]
