from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register("product-categories", views.CategoryViewSet, basename="product-category")
router.register("products", views.ProductViewSet, basename="product")
router.register("suppliers", views.SupplierViewSet, basename="supplier")
router.register("stock/batches", views.BatchViewSet, basename="stock-batch")
router.register("stock/movements", views.MovementViewSet, basename="stock-movement")
router.register("purchase-orders", views.PurchaseOrderViewSet, basename="purchase-order")

urlpatterns = [
    path("stock/receive/", views.ReceiveView.as_view(), name="stock-receive"),
    path("stock/write-off/", views.WriteOffView.as_view(), name="stock-write-off"),
    path("stock/count/", views.CountView.as_view(), name="stock-count"),
    path("stock/transfer/", views.TransferView.as_view(), name="stock-transfer"),
    path("stock/alerts/", views.AlertsView.as_view(), name="stock-alerts"),
    path("stock/valuation/", views.ValuationView.as_view(), name="stock-valuation"),
    *router.urls,
]
