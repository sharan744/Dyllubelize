from django.urls import path
from . import views

urlpatterns = [
    path("", views.catalogue_browse, name="catalogue"),
    path("product/<int:pk>/", views.product_detail, name="product_detail"),
    path("pdf/", views.catalogue_pdf, name="catalogue_pdf"),
    path("pdf/s/<str:token>/", views.catalogue_pdf_signed, name="catalogue_pdf_signed"),
    # Categories
    path("categories/", views.category_list, name="category_list"),
    path("categories/new/", views.category_create, name="category_create"),
    path("categories/<int:pk>/edit/", views.category_edit, name="category_edit"),
    path("categories/<int:pk>/toggle/", views.category_toggle, name="category_toggle"),
    # Products
    path("products/", views.product_list, name="product_list"),
    path("products/new/", views.product_create, name="product_create"),
    path("products/<int:pk>/edit/", views.product_edit, name="product_edit"),
    path("products/<int:pk>/toggle/", views.product_toggle, name="product_toggle"),
    path("products/<int:pk>/delete/", views.product_delete, name="product_delete"),
]
