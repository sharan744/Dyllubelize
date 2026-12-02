"""Stock now leaves the shelf when the INVOICE is created, not when the order
is placed. Orders placed earlier (not invoiced yet) already took their stock —
this puts it back so it is taken again, correctly, when they are invoiced.

    python manage.py release_uninvoiced_stock            # preview
    python manage.py release_uninvoiced_stock --apply    # do it

Safe to run more than once.
"""
from django.core.management.base import BaseCommand
from django.db import transaction


class Command(BaseCommand):
    help = "Return stock taken by orders that are not invoiced yet."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **opts):
        from accounting.models import Invoice
        from orders.models import Order

        apply = opts["apply"]
        orders = []
        for o in Order.objects.filter(stock_committed=True).order_by("id"):
            inv = Invoice.objects.filter(order=o).exclude(journal=None).exclude(status="void").first()
            if inv:
                continue          # invoiced: its stock correctly stays out
            orders.append(o)

        for o in orders:
            items = list(o.items.select_related("product"))
            self.stdout.write(f"  {o.order_no} ({o.get_status_display()}): {len(items)} line(s) back to stock")
            if apply:
                with transaction.atomic():
                    o.release_stock(note=f"Order {o.order_no} not invoiced yet — stock now taken at invoicing")

        verb = "Returned" if apply else "Would return"
        self.stdout.write(self.style.SUCCESS(f"{verb} stock for {len(orders)} order(s)."))
        if orders and not apply:
            self.stdout.write("Run again with --apply to do it.")
