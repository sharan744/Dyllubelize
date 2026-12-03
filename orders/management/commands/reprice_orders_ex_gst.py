"""Catalogue prices include GST. Orders placed before this fix stored the full
catalogue price on the line and then added GST on top (GST charged twice).
This re-prices those lines to the price WITHOUT GST (e.g. $30.00 -> $26.67),
so with GST added back the customer pays the catalogue price.

    python manage.py reprice_orders_ex_gst            # preview — changes nothing
    python manage.py reprice_orders_ex_gst --apply    # make the changes

 * Only orders that are NOT invoiced yet are changed. Invoices already
   generated are left exactly as they are (client's decision).
 * Only lines still at the catalogue price are changed (lines whose price
   someone edited by hand are left alone).
 * Safe to run more than once.
"""
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction


class Command(BaseCommand):
    help = "Re-price old order lines from GST-inclusive to GST-exclusive."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **opts):
        from accounting import services as acc
        from accounting.models import Invoice
        from orders.models import Order, OrderStatus, price_ex_gst

        apply = opts["apply"]
        changed_orders = skipped = 0
        for o in Order.objects.exclude(status__in=[OrderStatus.REJECTED, OrderStatus.CANCELLED]).order_by("id"):
            if Invoice.objects.filter(order=o).exists():
                skipped += 1
                continue          # already invoiced: leave the invoice as it is
            inv = None

            fixes = []
            for it in o.items.select_related("product"):
                p = it.product
                if not p or it.unit_price != p.selling_price:
                    continue          # already converted, or price edited by hand
                net = price_ex_gst(it.unit_price, p)
                if net != it.unit_price:
                    fixes.append((it, it.unit_price, net))
            if not fixes:
                continue

            changed_orders += 1
            old_total = inv.total if inv else o.total_with_tax
            where = f"invoice {inv.number}" if inv else "not invoiced yet"
            self.stdout.write(f"  {o.order_no} ({o.customer}, {where}): {len(fixes)} line(s), "
                              f"e.g. {fixes[0][1]:.2f} -> {fixes[0][2]:.2f}")
            if not apply:
                continue
            with transaction.atomic():
                for it, gross, net in fixes:
                    it.unit_price = net
                    it.save(update_fields=["unit_price"])
                    if inv:
                        inv.lines.filter(product=it.product, unit_price=gross).update(unit_price=net)
                if inv:
                    inv.refresh_from_db()
                    acc.post_invoice(inv)
                    new_total = inv.total
                else:
                    o.refresh_from_db()
                    new_total = o.total_with_tax
            self.stdout.write(f"     total {old_total:,.2f} -> {new_total:,.2f}")

        verb = "Re-priced" if apply else "Would re-price"
        self.stdout.write(self.style.SUCCESS(
            f"{verb} {changed_orders} order(s). Already invoiced (left unchanged): {skipped}"))
        if changed_orders and not apply:
            self.stdout.write("Run again with --apply to make these changes.")
