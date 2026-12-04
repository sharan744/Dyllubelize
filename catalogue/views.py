from django.contrib import messages
from django.db.models import Q
from django.shortcuts import render, redirect, get_object_or_404

from core.permissions import role_required, access_required, RoleRequiredMixin, ALL_STAFF
from .forms import CategoryForm, ProductForm
from .models import Category, Product, ProductSpec, COMMON_SPECS


def _save_specs(request, product):
    """Rebuild a product's specification rows from the submitted form arrays."""
    labels = request.POST.getlist("spec_label")
    values = request.POST.getlist("spec_value")
    product.specs.all().delete()
    pos = 0
    for i, label in enumerate(labels):
        label = (label or "").strip()
        value = (values[i] if i < len(values) else "").strip()
        if not label or not value:
            continue
        ProductSpec.objects.create(product=product, label=label[:80],
                                   value=value[:200], position=pos)
        pos += 1


@role_required(*ALL_STAFF)
def product_detail(request, pk):
    product = get_object_or_404(
        Product.objects.select_related("category").prefetch_related("specs"), pk=pk)
    return render(request, "catalogue/product_detail.html", {
        "product": product,
        "similar": product.similar_products(),
    })


@access_required("view_catalogue")
def catalogue_browse(request):
    """Read-only catalogue for everyone; management links appear for admins."""
    q = request.GET.get("q", "").strip()
    cat = request.GET.get("category", "")
    products = Product.objects.filter(is_active=True).select_related("category")
    if q:
        products = products.filter(Q(name__icontains=q) | Q(sku__icontains=q))
    if cat:
        products = products.filter(category__slug=cat)
    categories = Category.objects.filter(is_active=True)
    return render(request, "catalogue/browse.html", {
        "products": products, "categories": categories,
        "q": q, "active_cat": cat,
    })


# ---------------- Category management (admin) ----------------
@role_required()
def category_list(request):
    categories = Category.objects.all()
    return render(request, "catalogue/category_list.html", {"categories": categories})


@role_required()
def category_create(request):
    form = CategoryForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Category added.")
        return redirect("category_list")
    return render(request, "catalogue/category_form.html", {"form": form, "title": "Add Category"})


@role_required()
def category_edit(request, pk):
    category = get_object_or_404(Category, pk=pk)
    form = CategoryForm(request.POST or None, instance=category)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Category updated.")
        return redirect("category_list")
    return render(request, "catalogue/category_form.html",
                  {"form": form, "title": f"Edit {category.name}"})


@role_required()
def category_toggle(request, pk):
    category = get_object_or_404(Category, pk=pk)
    category.is_active = not category.is_active
    category.save()
    messages.info(request, f"Category “{category.name}” "
                           f"{'activated' if category.is_active else 'deactivated'}.")
    return redirect("category_list")


# ---------------- Product management (admin) ----------------
@role_required()
def product_list(request):
    q = request.GET.get("q", "").strip()
    products = Product.objects.select_related("category").all()
    if q:
        products = products.filter(Q(name__icontains=q) | Q(sku__icontains=q))
    return render(request, "catalogue/product_list.html", {"products": products, "q": q})


@role_required()
def product_create(request):
    form = ProductForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        product = form.save()
        _save_specs(request, product)
        messages.success(request, "Product added.")
        return redirect("product_list")
    return render(request, "catalogue/product_form.html", {
        "form": form, "title": "Add Product",
        "common_specs": COMMON_SPECS, "specs": []})


@role_required()
def product_edit(request, pk):
    product = get_object_or_404(Product, pk=pk)
    form = ProductForm(request.POST or None, request.FILES or None, instance=product)
    if request.method == "POST" and form.is_valid():
        form.save()
        _save_specs(request, product)
        messages.success(request, "Product updated.")
        return redirect("product_list")
    return render(request, "catalogue/product_form.html", {
        "form": form, "title": f"Edit {product.name}",
        "common_specs": COMMON_SPECS,
        "specs": [{"label": s.label, "value": s.value} for s in product.specs.all()]})


@role_required()
def product_toggle(request, pk):
    product = get_object_or_404(Product, pk=pk)
    product.is_active = not product.is_active
    product.save()
    messages.info(request, f"Product “{product.name}” "
                           f"{'activated' if product.is_active else 'deactivated'}.")
    return redirect("product_list")


@role_required()
def product_delete(request, pk):
    product = get_object_or_404(Product, pk=pk)
    if request.method != "POST":
        return redirect("product_list")
    name = product.name
    # Don't wipe history: block delete when it's used in any order or PO.
    from orders.models import OrderItem
    from inventory.models import PurchaseOrderLine
    used = (OrderItem.objects.filter(product=product).exists()
            or PurchaseOrderLine.objects.filter(product=product).exists())
    if used:
        messages.error(request, f"“{name}” can't be deleted — it's used in orders "
                        "or purchase orders. Turn it Off to hide it instead.")
        return redirect("product_list")
    try:
        product.delete()
        messages.success(request, f"Product “{name}” deleted.")
    except Exception as e:
        messages.error(request, f"Could not delete “{name}”: {e}")
    return redirect("product_list")


# ---------------- Catalogue PDF (CR-UDL-001) ----------------
PDF_LINK_SALT = "udl.catalogue.pdf"
PDF_LINK_MAX_AGE = 15 * 60          # seconds a mobile download link stays valid


def _parse_cat_ids(raw):
    ids = []
    for part in (raw or "").replace(" ", "").split(","):
        if part.isdigit():
            ids.append(int(part))
    return ids


def _pdf_file(path, with_prices, layout="grid"):
    from django.http import FileResponse
    from django.utils import timezone as _tz
    name = (f"UDL_Catalogue_{_tz.localdate():%Y-%m-%d}{'_detailed' if layout == 'detailed' else ''}"
            f"{'' if with_prices else '_no_prices'}.pdf")
    return FileResponse(open(path, "rb"), content_type="application/pdf",
                        as_attachment=False, filename=name)


def _pdf_or_preparing(category_ids, with_prices, html_refresh=False, layout="grid"):
    """The PDF if it is ready; otherwise start building it and answer 202
    (JSON for the web page, a self-refreshing page for a phone browser)."""
    from django.http import HttpResponse, JsonResponse
    from .pdf_catalogue import start_catalogue_pdf
    path = start_catalogue_pdf(category_ids or None, with_prices=with_prices, layout=layout)
    if path:
        return _pdf_file(path, with_prices, layout)
    if html_refresh:
        return HttpResponse(
            '<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta http-equiv="refresh" content="5"><title>Preparing catalogue…</title>'
            '<body style="font-family:system-ui,sans-serif;text-align:center;padding:60px 20px;color:#333">'
            '<h2>Preparing your catalogue…</h2><p>This page refreshes by itself and the PDF opens '
            'as soon as it is ready. The first time can take a minute or two.</p></body>', status=202)
    return JsonResponse({"status": "preparing"}, status=202)


@access_required("view_catalogue")
def catalogue_pdf(request):
    """Options page; with ?go=1 it returns the PDF."""
    categories = Category.objects.filter(is_active=True).order_by("name")
    if request.GET.get("go"):
        ids = [int(x) for x in request.GET.getlist("cat") if x.isdigit()]
        with_prices = request.GET.get("prices") == "1"
        layout = "detailed" if request.GET.get("layout") == "detailed" else "grid"
        return _pdf_or_preparing(ids, with_prices, layout=layout)
    return render(request, "catalogue/catalogue_pdf.html", {"categories": categories})


def catalogue_pdf_signed(request, token):
    """Download link for the mobile app (opened in the phone's browser, which
    has no login). The link is signed and expires after 15 minutes."""
    from django.core import signing
    from django.http import HttpResponseForbidden
    try:
        data = signing.loads(token, salt=PDF_LINK_SALT, max_age=PDF_LINK_MAX_AGE)
    except signing.BadSignature:
        return HttpResponseForbidden("This catalogue link has expired. Please download it again from the app.")
    return _pdf_or_preparing(data.get("c") or [], bool(data.get("p")), html_refresh=True,
                             layout="detailed" if data.get("l") == "d" else "grid")
