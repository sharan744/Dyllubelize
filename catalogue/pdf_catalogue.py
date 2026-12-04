"""Product catalogue PDF (Change Request CR-UDL-001, Option B).

build_catalogue_pdf(category_ids=None, with_prices=True) -> absolute path of a PDF

 * Cover page: DYLLU logo, company name, contact details, date and the list of
   categories in the file.
 * One section per category, products in a 3-column grid: photo, name, SKU
   and (optionally) the GST-inclusive selling price.
 * Photos use small 360px copies, so ~800 products stay around 10-20 MB.
 * The finished PDF is cached on disk and re-used until a product, price,
   photo or category in it changes, so repeat downloads are instant.
"""
import hashlib
import io
import os
import threading

from django.conf import settings
from django.contrib.staticfiles import finders
from django.utils import timezone

PDF_PHOTO_PX = 360
PDF_PHOTO_QUALITY = 72
CACHE_DIR = "catalogue_pdf"

# DYLLU brand colours
ORANGE = "#E96B0C"
GREY = "#5F6066"
LIME = "#C8D400"
INK = "#1F1D26"
MUTE = "#7A7884"
LINE = "#E4E1E8"
CARD = "#F7F6F8"


def _products(category_ids):
    from catalogue.models import Category, Product
    cats = Category.objects.filter(is_active=True)
    if category_ids:
        cats = cats.filter(pk__in=category_ids)
    cats = list(cats.order_by("name"))
    prods = (Product.objects.filter(is_active=True, category__in=cats)
             .select_related("category").prefetch_related("specs")
             .order_by("category__name", "name"))
    return cats, list(prods)


def _fingerprint(cats, prods, with_prices, layout="grid"):
    from core.models import SiteSetting
    s = SiteSetting.get()
    h = hashlib.sha1()
    h.update(f"v7|{layout}|{with_prices}|{s.company_name}|{s.address}|{s.phone}|{s.email}|"
             f"{getattr(s, 'tax_enabled', False)}|{timezone.localdate():%Y-%m}".encode())
    for c in cats:
        h.update(f"c{c.pk}:{c.name}|".encode())
    for p in prods:
        h.update(f"p{p.pk}:{p.name}:{p.sku}:{p.selling_price}:{p.unit}:{p.image.name if p.image else ''}|".encode())
        if layout == "detailed":
            h.update(f"{p.brand}|{p.long_description}|".encode())
            for sp in p.specs.all():
                h.update(f"{sp.label}={sp.value}|".encode())
    return h.hexdigest()[:20]


def _layout(layout):
    return "detailed" if layout == "detailed" else "grid"


def catalogue_pdf_path(category_ids=None, with_prices=True, layout="grid"):
    """Where this catalogue's PDF is (or will be) cached, and whether it is ready."""
    layout = _layout(layout)
    cats, prods = _products(category_ids)
    key = _fingerprint(cats, prods, with_prices, layout)
    out_dir = os.path.join(settings.MEDIA_ROOT, CACHE_DIR)
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"catalogue_{key}.pdf")
    return path, os.path.exists(path)


_building = set()
_lock = threading.Lock()


def start_catalogue_pdf(category_ids=None, with_prices=True, layout="grid"):
    """Return the PDF path if ready; otherwise build it in a background thread
    (so a slow first build is not cut off by the web server's time limit) and
    return None. Calling again while it builds does not start a second build."""
    path, ready = catalogue_pdf_path(category_ids, with_prices, layout)
    if ready:
        return path
    with _lock:
        if path in _building:
            return None
        _building.add(path)

    def run():
        from django.db import close_old_connections
        try:
            build_catalogue_pdf(category_ids, with_prices, layout)
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Catalogue PDF build failed")
        finally:
            close_old_connections()
            with _lock:
                _building.discard(path)

    threading.Thread(target=run, daemon=True).start()
    return None


def build_catalogue_pdf(category_ids=None, with_prices=True, layout="grid"):
    layout = _layout(layout)
    cats, prods = _products(category_ids)
    key = _fingerprint(cats, prods, with_prices, layout)
    out_dir = os.path.join(settings.MEDIA_ROOT, CACHE_DIR)
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"catalogue_{key}.pdf")
    if os.path.exists(path):
        return path
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "wb") as fh:
        fh.write(_render(cats, prods, with_prices, layout))
    os.replace(tmp, path)
    # keep the folder small: drop catalogues older than the newest 20
    try:
        files = sorted((os.path.join(out_dir, f) for f in os.listdir(out_dir) if f.endswith(".pdf")),
                       key=os.path.getmtime, reverse=True)
        for f in files[20:]:
            os.remove(f)
    except OSError:
        pass
    return path


# ---------------------------------------------------------------------------
def _render(cats, prods, with_prices, layout="grid"):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (BaseDocTemplate, Frame, Image, KeepTogether, NextPageTemplate,
                                    PageBreak, PageTemplate, Paragraph, Spacer, Table, TableStyle)

    from catalogue.thumbs import ensure_thumb
    from core.models import SiteSetting

    site = SiteSetting.get()
    cur = getattr(site, "currency_symbol", "$") or "$"
    incl = " incl. GST" if getattr(site, "tax_enabled", False) else ""
    C = colors.HexColor
    W, H = A4
    M = 14 * mm

    def st(name, **kw):
        base = dict(fontName="Helvetica", fontSize=8.5, leading=10.5, textColor=C(INK))
        base.update(kw)
        return ParagraphStyle(name, **base)

    s_name = st("n", fontName="Helvetica-Bold", fontSize=8.2, leading=10, alignment=TA_CENTER)
    s_sku = st("k", fontSize=7, leading=9, textColor=C(MUTE), alignment=TA_CENTER)
    s_price = st("p", fontName="Helvetica-Bold", fontSize=10, leading=12, textColor=C(ORANGE), alignment=TA_CENTER)
    s_cat = st("c", fontName="Helvetica-Bold", fontSize=15, leading=18, textColor=colors.white)
    s_catn = st("cn", fontSize=8.5, leading=11, textColor=colors.white, alignment=2)

    def esc(t):
        # Full-width / special characters (e.g. "（", "＂", "×") -> plain ones the
        # PDF font can draw; anything still unknown is dropped instead of showing ■.
        import unicodedata
        t = unicodedata.normalize("NFKC", t or "")
        for a, b in (("\u2018", "'"), ("\u2019", "'"), ("\u201c", '"'), ("\u201d", '"'),
                     ("\u2013", "-"), ("\u2014", "-"), ("\u2033", '"'), ("\u2032", "'"), ("\u00d7", "x")):
            t = t.replace(a, b)
        t = t.encode("latin-1", "ignore").decode("latin-1")
        return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    # ---- page decorations -------------------------------------------------
    logo = finders.find("img/dyllu-logo.png") or os.path.join(settings.STATIC_ROOT or "", "img/dyllu-logo.png")
    stamp = timezone.localdate().strftime("%B %Y")

    def page_chrome(canv, doc):
        canv.saveState()
        canv.setFillColor(C(ORANGE)); canv.rect(0, H - 6, W, 6, stroke=0, fill=1)
        canv.setFont("Helvetica-Bold", 8); canv.setFillColor(C(GREY))
        canv.drawString(M, H - 18, f"{site.company_name} · Product Catalogue")
        canv.setFont("Helvetica", 8); canv.setFillColor(C(MUTE))
        canv.drawRightString(W - M, H - 18, stamp)
        canv.setStrokeColor(C(LINE)); canv.setLineWidth(0.6); canv.line(M, 14 * mm, W - M, 14 * mm)
        contact = " · ".join(x for x in [site.phone, site.email] if x)
        canv.drawString(M, 9 * mm, contact)
        canv.drawRightString(W - M, 9 * mm, f"Page {doc.page}")
        canv.restoreState()

    def cover(canv, doc):
        canv.saveState()
        canv.setFillColor(C(GREY)); canv.rect(0, 0, W, H, stroke=0, fill=1)
        canv.setFillColor(C(ORANGE)); canv.rect(0, 0, W, H * 0.34, stroke=0, fill=1)
        canv.setFillColor(C(LIME)); canv.rect(0, H * 0.34, W, 5, stroke=0, fill=1)
        if logo and os.path.exists(logo):
            lw = W * 0.52
            canv.drawImage(logo, (W - lw) / 2, H * 0.50, width=lw, height=lw * 667 / 782,
                           mask="auto", preserveAspectRatio=True)
        canv.setFillColor(colors.white)
        canv.setFont("Helvetica-Bold", 30); canv.drawCentredString(W / 2, H * 0.43, "PRODUCT CATALOGUE")
        canv.setFont("Helvetica", 12); canv.setFillColor(C(LIME))
        canv.drawCentredString(W / 2, H * 0.40, stamp.upper())
        # company block on the orange band
        canv.setFillColor(colors.white)
        canv.setFont("Helvetica-Bold", 16); canv.drawString(M + 6, H * 0.34 - 44, site.company_name)
        canv.setFont("Helvetica", 10)
        y = H * 0.34 - 62
        for line in [l.strip() for l in (site.address or "").splitlines() if l.strip()][:3]:
            canv.drawString(M + 6, y, line); y -= 14
        for x in [site.phone, site.email]:
            if x:
                canv.drawString(M + 6, y, x); y -= 14
        canv.setFont("Helvetica-Bold", 10)
        n = len(prods)
        canv.drawRightString(W - M - 6, H * 0.34 - 44, f"{n} products · {len(cats)} categories")
        if with_prices:
            canv.setFont("Helvetica", 9)
            canv.drawRightString(W - M - 6, H * 0.34 - 60, f"Prices in {getattr(site, 'currency_code', 'BZD')}{incl}")
        canv.restoreState()

    frame = Frame(M, 18 * mm, W - 2 * M, H - 18 * mm - 26 * mm, id="body",
                  leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    doc = BaseDocTemplate(io.BytesIO(), pagesize=A4, title=f"{site.company_name} – Product Catalogue",
                          author=site.company_name)
    doc.addPageTemplates([
        PageTemplate(id="cover", frames=[Frame(0, 0, W, H, id="c")], onPage=cover),
        PageTemplate(id="body", frames=[frame], onPage=page_chrome),
    ])
    buf = doc.filename

    story = [NextPageTemplate("body"), PageBreak()]

    # ---- contents ---------------------------------------------------------
    counts = {}
    for p in prods:
        counts[p.category_id] = counts.get(p.category_id, 0) + 1
    story.append(Paragraph("Categories", st("h", fontName="Helvetica-Bold", fontSize=16, leading=20, textColor=C(GREY))))
    story.append(Spacer(1, 6))
    rows = [[Paragraph(f"<b>{esc(c.name)}</b>", st("ci", fontSize=9.5, leading=12)),
             Paragraph(f"{counts.get(c.pk, 0)} products", st("cc", fontSize=9, leading=12, textColor=C(MUTE)))]
            for c in cats if counts.get(c.pk)]
    if rows:
        half = (len(rows) + 1) // 2
        left, right = rows[:half], rows[half:] + [["", ""]] * (half - len(rows[half:]))
        grid = [l + [""] + r for l, r in zip(left, right)]
        cw = (W - 2 * M - 8 * mm) / 2
        t = Table(grid, colWidths=[cw * 0.68, cw * 0.32, 8 * mm, cw * 0.68, cw * 0.32])
        t.setStyle(TableStyle([("LINEBELOW", (0, 0), (1, -1), 0.4, C(LINE)),
                               ("LINEBELOW", (3, 0), (4, -1), 0.4, C(LINE)),
                               ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                               ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
        story.append(t)
    story.append(PageBreak())

    # ---- product grid -----------------------------------------------------
    cols = 3
    gap = 4 * mm
    cw = (W - 2 * M - gap * (cols - 1)) / cols
    img_box = cw - 8 * mm

    def photo(p):
        rel = ensure_thumb(p.image, size=PDF_PHOTO_PX, quality=PDF_PHOTO_QUALITY) if p.image else None
        fp = os.path.join(settings.MEDIA_ROOT, rel) if rel else None
        if fp and os.path.exists(fp):
            try:
                from PIL import Image as PILImage
                with PILImage.open(fp) as im:
                    iw, ih = im.size
                sc = min(img_box / iw, img_box * 0.66 / ih)
                return Image(fp, width=iw * sc, height=ih * sc)
            except Exception:
                pass
        ph = Table([[Paragraph((p.name or "?")[:1].upper(),
                               st("ph", fontName="Helvetica-Bold", fontSize=28, leading=30,
                                  textColor=C(MUTE), alignment=TA_CENTER))]],
                   colWidths=[img_box * 0.5], rowHeights=[img_box * 0.45])
        ph.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), C(LINE)),
                                ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
        return ph

    def card(p):
        parts = [[photo(p)], [Paragraph(esc(p.name), s_name)], [Paragraph(esc(p.sku), s_sku)]]
        if with_prices:
            parts.append([Paragraph(f"{cur}{p.selling_price:,.2f}"
                                    f"<font size='6.5' color='{MUTE}'> / {esc(p.get_unit_display())}</font>",
                                    s_price)])
        t = Table(parts, colWidths=[cw - 4], rowHeights=[img_box * 0.68] + [None] * (len(parts) - 1))
        t.setStyle(TableStyle([("ALIGN", (0, 0), (-1, -1), "CENTER"),
                               ("VALIGN", (0, 0), (0, 0), "MIDDLE"),
                               ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        return t

    # ---- detailed layout: one product per row with description & specs ----
    d_img = 52 * mm
    d_txt = W - 2 * M - d_img - 10 * mm
    s_dname = st("dn", fontName="Helvetica-Bold", fontSize=11, leading=14)
    s_dmeta = st("dm", fontSize=8, leading=11, textColor=C(MUTE))
    s_dprice = st("dp", fontName="Helvetica-Bold", fontSize=12, leading=15, textColor=C(ORANGE))
    s_ddesc = st("dd", fontSize=8.5, leading=11.5)
    s_dlab = st("dl", fontName="Helvetica-Bold", fontSize=7.8, leading=10, textColor=C(GREY))
    s_dval = st("dv", fontSize=7.8, leading=10)

    def photo_box(p, box):
        rel = ensure_thumb(p.image, size=PDF_PHOTO_PX, quality=PDF_PHOTO_QUALITY) if p.image else None
        fp = os.path.join(settings.MEDIA_ROOT, rel) if rel else None
        if fp and os.path.exists(fp):
            try:
                from PIL import Image as PILImage
                with PILImage.open(fp) as im:
                    iw, ih = im.size
                sc = min(box / iw, box / ih)
                return Image(fp, width=iw * sc, height=ih * sc)
            except Exception:
                pass
        return Paragraph((p.name or "?")[:1].upper(),
                         st("ph2", fontName="Helvetica-Bold", fontSize=30, leading=34,
                            textColor=C(MUTE), alignment=TA_CENTER))

    def detail_row(p):
        info = [Paragraph(esc(p.name), s_dname)]
        meta = [f"SKU: <b>{esc(p.sku)}</b>"]
        if p.brand:
            meta.append(f"Brand: {esc(p.brand)}")
        meta.append(f"Unit: {esc(p.get_unit_display())}")
        info.append(Paragraph("&nbsp;&nbsp;·&nbsp;&nbsp;".join(meta), s_dmeta))
        if with_prices:
            info.append(Spacer(1, 3))
            info.append(Paragraph(f"{cur}{p.selling_price:,.2f}"
                                  f"<font size='7.5' color='{MUTE}'> / {esc(p.get_unit_display())}{incl}</font>",
                                  s_dprice))
        desc = (p.long_description or "").strip()
        if desc:
            if len(desc) > 1500:
                desc = desc[:1500].rsplit(" ", 1)[0] + "…"
            info.append(Spacer(1, 4))
            info.append(Paragraph(esc(desc).replace("\r", "").replace("\n", "<br/>"), s_ddesc))
        specs = [sp for sp in p.specs.all() if sp.label and sp.value]
        if specs:
            info.append(Spacer(1, 5))
            # two label/value pairs per line
            rows_ = []
            for i in range(0, len(specs), 2):
                pair = specs[i:i + 2]
                r = []
                for sp in pair:
                    r += [Paragraph(esc(sp.label), s_dlab), Paragraph(esc(sp.value), s_dval)]
                r += ["", ""] * (2 - len(pair))
                rows_.append(r)
            q = d_txt / 2
            spt = Table(rows_, colWidths=[q * 0.42, q * 0.58, q * 0.42, q * 0.58])
            spt.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                     ("LINEBELOW", (0, 0), (-1, -1), 0.3, C(LINE)),
                                     ("LEFTPADDING", (0, 0), (-1, -1), 2), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                                     ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
            info.append(spt)
        row = Table([[photo_box(p, d_img - 6), info]], colWidths=[d_img, d_txt + 10 * mm])
        row.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("ALIGN", (0, 0), (0, 0), "CENTER"),
                                 ("BACKGROUND", (0, 0), (0, 0), C(CARD)),
                                 ("BOX", (0, 0), (-1, -1), 0.5, C(LINE)),
                                 ("LEFTPADDING", (1, 0), (1, 0), 10), ("RIGHTPADDING", (1, 0), (1, 0), 8),
                                 ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
        return row

    by_cat = {}
    for p in prods:
        by_cat.setdefault(p.category_id, []).append(p)

    first = True
    for c in cats:
        items = by_cat.get(c.pk)
        if not items:
            continue
        if not first:
            story.append(PageBreak())      # every category starts on a new page
        first = False
        band = Table([[Paragraph(esc(c.name), s_cat), Paragraph(f"{len(items)} products", s_catn)]],
                     colWidths=[(W - 2 * M) * 0.75, (W - 2 * M) * 0.25])
        band.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), C(GREY)),
                                  ("LINEBELOW", (0, 0), (-1, -1), 3, C(ORANGE)),
                                  ("ALIGN", (1, 0), (1, 0), "RIGHT"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                  ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                                  ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]))
        if layout == "detailed":
            story.append(KeepTogether([band, Spacer(1, 6), detail_row(items[0])]))
            for p in items[1:]:
                story.append(Spacer(1, 6))
                story.append(KeepTogether([detail_row(p)]))
            continue
        rows = []
        for i in range(0, len(items), cols):
            row = [card(p) for p in items[i:i + cols]]
            row += [""] * (cols - len(row))
            rows.append(row)
        colw = []
        for i in range(cols):
            colw.append(cw)
            if i < cols - 1:
                colw.append(gap)
        grid_rows = []
        for r in rows:
            gr = []
            for i, cell in enumerate(r):
                gr.append(cell)
                if i < cols - 1:
                    gr.append("")
            grid_rows.append(gr)
        grid = Table(grid_rows, colWidths=colw, repeatRows=0)
        ts = [("VALIGN", (0, 0), (-1, -1), "TOP"),
              ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
              ("LEFTPADDING", (0, 0), (-1, -1), 2), ("RIGHTPADDING", (0, 0), (-1, -1), 2)]
        for ri, r in enumerate(rows):
            for ci, cell in enumerate(r):
                if cell != "":
                    x = ci * 2
                    ts.append(("BACKGROUND", (x, ri), (x, ri), C(CARD)))
                    ts.append(("BOX", (x, ri), (x, ri), 0.5, C(LINE)))
        grid.setStyle(TableStyle(ts))
        # keep the heading with the first row of cards
        first_row = Table([grid_rows[0]], colWidths=colw)
        first_row.setStyle(TableStyle([t for t in ts if not (isinstance(t[1], tuple) and t[1][1] > 0)]))
        story.append(KeepTogether([band, Spacer(1, 6), first_row]))
        if len(grid_rows) > 1:
            rest = Table(grid_rows[1:], colWidths=colw)
            rest_ts = []
            for t in ts:
                if t[0] in ("BACKGROUND", "BOX"):
                    if t[1][1] >= 1:
                        rest_ts.append((t[0], (t[1][0], t[1][1] - 1), (t[2][0], t[2][1] - 1)) + t[3:])
                else:
                    rest_ts.append(t)
            rest.setStyle(TableStyle(rest_ts))
            story.append(rest)

    if not prods:
        story.append(Paragraph("No products in the selected categories.", st("e", fontSize=11)))

    doc.build(story)
    return buf.getvalue()
