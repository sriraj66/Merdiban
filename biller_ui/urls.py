from django.urls import path

from . import views

app_name = "biller"
urlpatterns = [
    path("", views.billing, name="billing"),
    path("purchase/", views.purchase, name="purchase"),
    path("sales-return/", views.sales_return, name="sales_return"),
    path("purchase-return/", views.purchase_return, name="purchase_return"),
    path("api/bill/", views.api_bill_lookup, name="api_bill"),
    path("bills/", views.bills, name="bills"),
    path("bills/retry/", views.retry, name="retry"),
    path("bills/<uuid:pk>/cancel/", views.cancel, name="cancel"),
    path("bills/<uuid:pk>/print/", views.print_bill, name="print"),
    path("search/", views.search, name="search"),
    path("status/", views.status, name="status"),
    path("api/item/", views.api_item, name="api_item"),
    path("api/items/", views.api_items_search, name="api_items"),
    path("api/parties/", views.api_parties_search, name="api_parties"),
    path("api/party/", views.api_party_create, name="api_party_create"),
    path("api/preview/", views.api_preview, name="api_preview"),
    path("api/save/", views.api_save, name="api_save"),
]
