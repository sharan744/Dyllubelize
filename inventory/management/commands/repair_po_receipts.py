"""Fix Purchase Orders that were received before the stock-tracking fix.

    python manage.py repair_po_receipts            # show what would change
    python manage.py repair_po_receipts --apply    # actually fix it

For every RECEIVED purchase order:
  * any line whose quantity never reached stock (product had "Track stock"
    off) -> switch tracking on and add the received quantity to stock;
  * if no supplier bill / accounting entry exists -> create and post it
    (Dr Inventory Asset, Cr Accounts Payable), plus landed-cost expenses.
Safe to run more than once: lines already in stock and POs already billed
are skipped.
"""
from django.core.management.base import BaseCommand
from django.db import transaction

from catalogue.models import StockMovement
from inventory.models import PurchaseOrder


class Command(BaseCommand):
    help = "Add missing stock and accounting entries for already-received POs."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Make the changes (default: preview only).")
        parser.add_argument("--po", help="Only this PO number, e.g. PO-26-0005")

    def handle(self, *args, **opts):
        from accounting import services as acc

        apply = opts["apply"]
        qs = PurchaseOrder.objects.filter(status=PurchaseOrder.Status.RECEIVED).order_by("id")
        if opts.get("po"):
            qs = qs.filter(po_no=opts["po"])
        stock_fixes = bill_fixes = errors = 0

        for po in qs:
            for line in po.lines.select_related("product"):
                p, qty = line.product, line.qty_received
                if not p or not qty:
                    continue
                already = StockMovement.objects.filter(
                    product=p, kind=StockMovement.Kind.RESTOCK,
                    note__startswith=po.po_no).exists()
                if already:
                    continue
                stock_fixes += 1
                self.stdout.write(f"  {po.po_no}: +{qty:g} {p.sku} ({p.name})"
                                  f"{'' if p.track_stock else '  [turning stock tracking on]'}")
                if apply:
                    with transaction.atomic():
                        if not p.track_stock:
                            p.track_stock = True
                            p.save(update_fields=["track_stock"])
                        p.adjust_stock(qty, StockMovement.Kind.RESTOCK, user=po.received_by,
                                       note=f"{po.po_no} — goods received (repair)")

            if not po.bills.exists():
                bill_fixes += 1
                self.stdout.write(f"  {po.po_no}: missing accounting entry -> create bill")
                if apply:
                    try:
                        bill = acc.bill_from_po(po, user=po.received_by)
                        if bill is None:
                            errors += 1
                            self.stdout.write(self.style.WARNING(
                                f"     {po.po_no}: nothing to bill (all line costs are 0?)"))
                    except Exception as exc:
                        errors += 1
                        self.stdout.write(self.style.ERROR(f"     {po.po_no}: FAILED — {type(exc).__name__}: {exc}"))

        verb = "Fixed" if apply else "Would fix"
        self.stdout.write(self.style.SUCCESS(
            f"{verb}: {stock_fixes} stock line(s), {bill_fixes} accounting entr(y/ies). Errors: {errors}"))
        if not apply and (stock_fixes or bill_fixes):
            self.stdout.write("Run again with --apply to make these changes.")
