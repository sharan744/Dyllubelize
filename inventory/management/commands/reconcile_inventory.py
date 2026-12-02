"""One-time clean-up so stock and the books agree to the cent.

    python manage.py reconcile_inventory            # preview — changes nothing
    python manage.py reconcile_inventory --apply    # make the changes

Steps (all safe to re-run — anything already fixed is skipped):
 1. Exact product cost: set each product's 6-decimal cost from the POs it was
    received on (weighted average), instead of the cost rounded to cents.
 2. Sales made before the stock arrived (product wasn't tracked then): take
    those order quantities out of stock now. Stock may go negative — that is
    correct if more was sold than received.
 3. Their invoices were posted with $0 cost of goods sold: give the order lines
    their cost and re-post the invoice so it books COGS / reduces Inventory.
 4. Whatever tiny rounding difference is left is posted as one "Inventory
    rounding adjustment". Goods already taken out of stock for orders that are
    NOT invoiced yet are still Inventory in the books (their cost moves to COGS
    only when invoiced), so their cost is added to the stock value before
    comparing. Any earlier rounding adjustment is replaced, not added to.
"""
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.core.management.base import BaseCommand
from django.utils import timezone

CENT = Decimal("0.01")
SIX = Decimal("0.000001")


class Command(BaseCommand):
    help = "Make stock value and the Inventory Asset account agree exactly."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Make the changes (default: preview).")

    def handle(self, *args, **opts):
        apply = opts["apply"]
        if apply:
            with transaction.atomic():
                self.run(apply=True)
        else:
            self.run(apply=False)

    # ------------------------------------------------------------------
    def run(self, apply):
        from accounting import services as acc
        from accounting.models import Account, Invoice, JournalEntry, JournalLine, JournalSource
        from catalogue.models import Product, StockMovement
        from inventory.models import PurchaseOrder, PurchaseOrderLine
        from orders.models import Order, OrderStatus

        acc.ensure_chart()
        inv_acc = Account.objects.get(code=acc.CODES["INVENTORY"])
        cogs_acc = Account.objects.get(code=acc.CODES["COGS"])
        w = self.stdout.write
        new_cost = {}        # product id -> exact cost after step 1
        stock_delta = {}     # product id -> stock change from step 2
        cogs_added = Decimal("0")

        def cost_of(p):
            return new_cost.get(p.id, p.unit_cost_exact)

        # 1 — exact cost from received PO lines (weighted average) ----------
        w(self.style.MIGRATE_HEADING("1. Exact product cost from purchase orders"))
        lines = (PurchaseOrderLine.objects
                 .filter(po__status=PurchaseOrder.Status.RECEIVED, qty_received__gt=0, unit_cost__gt=0)
                 .select_related("product"))
        sums = {}
        for l in lines:
            s = sums.setdefault(l.product_id, [l.product, Decimal("0"), Decimal("0")])
            s[1] += l.qty_received
            s[2] += l.qty_received * l.unit_cost
        changed = 0
        for pid, (p, qty, total) in sums.items():
            exact = (total / qty).quantize(SIX)
            if exact != Decimal(str(p.cost_exact or 0)):
                changed += 1
                new_cost[pid] = exact
                if apply:
                    p.cost_exact = exact
                    p.cost_price = exact.quantize(CENT)
                    p.save(update_fields=["cost_exact", "cost_price"])
        w(f"   {changed} product(s) get their exact cost (e.g. 3.456789 instead of 3.46)")

        # 2 — sales that never came out of stock ---------------------------
        w(self.style.MIGRATE_HEADING("2. Sales made before the stock arrived"))
        skip = [OrderStatus.DRAFT, OrderStatus.REJECTED, OrderStatus.CANCELLED]
        n2 = 0
        for o in Order.objects.filter(stock_committed=True).exclude(status__in=skip).order_by("id"):
            for it in o.items.select_related("product"):
                p = it.product
                if not p or not it.quantity:
                    continue
                if StockMovement.objects.filter(order=o, product=p).exists():
                    continue  # this line already moved stock
                n2 += 1
                stock_delta[p.id] = stock_delta.get(p.id, Decimal("0")) - it.quantity
                w(f"   {o.order_no}: -{it.quantity:g} {p.sku} ({p.name})  stock {p.stock_qty:g} -> "
                  f"{(p.stock_qty + stock_delta[p.id]):g}")
                if apply:
                    if not p.track_stock:
                        p.track_stock = True
                        p.save(update_fields=["track_stock"])
                    p.adjust_stock(-it.quantity, StockMovement.Kind.ORDER_OUT, order=o,
                                   note=f"Order {o.order_no} — taken from stock (repair)")
        if not n2:
            w("   nothing to fix")

        # 3 — invoices posted with no cost of goods sold --------------------
        w(self.style.MIGRATE_HEADING("3. Invoices posted without cost of goods sold"))
        n3 = 0
        for inv in Invoice.objects.exclude(order=None).exclude(journal=None).select_related("order"):
            if getattr(inv, "status", "") == "void":
                continue
            if inv.journal.lines.filter(account=cogs_acc).exists():
                continue
            o = inv.order
            cogs = Decimal("0")
            for it in o.items.select_related("product"):
                unit = Decimal(str(it.unit_cost or 0))
                if not unit and it.product:
                    unit = cost_of(it.product)
                    if apply and unit:
                        it.unit_cost = unit
                        it.save(update_fields=["unit_cost"])
                cogs += (unit * it.quantity).quantize(CENT)
            if cogs <= 0:
                continue
            n3 += 1
            cogs_added += cogs
            w(f"   Invoice {inv.number} ({o.order_no}): book cost of goods sold {cogs:,.2f} "
              f"(Dr COGS, Cr Inventory)")
            if apply:
                acc.post_invoice(inv)
        if not n3:
            w("   nothing to fix")

        # 4 — residual rounding --------------------------------------------
        w(self.style.MIGRATE_HEADING("4. Stock value vs Inventory Asset account"))
        # Earlier rounding adjustments are replaced (so re-running never stacks them).
        old_adj = list(JournalEntry.objects.filter(reference="INV-ROUNDING"))
        old_net = Decimal("0")
        for je in old_adj:
            t = je.lines.filter(account=inv_acc).aggregate(d=Sum("debit"), c=Sum("credit"))
            old_net += (t["d"] or Decimal("0")) - (t["c"] or Decimal("0"))

        valuation = Decimal("0")
        for p in Product.objects.filter(track_stock=True):
            qty = Decimal(str(p.stock_qty)) + (Decimal("0") if apply else stock_delta.get(p.id, Decimal("0")))
            valuation += (qty * (p.unit_cost_exact if apply else cost_of(p))).quantize(CENT)

        # Goods out of stock for orders not invoiced yet = still Inventory in the books.
        in_transit = Decimal("0")
        n_open = 0
        for o in Order.objects.filter(stock_committed=True).exclude(status__in=skip):
            inv = Invoice.objects.filter(order=o).exclude(journal=None).first()
            if inv and getattr(inv, "status", "") != "void":
                continue  # invoiced: its cost is already in COGS
            n_open += 1
            for it in o.items.select_related("product"):
                unit = Decimal(str(it.unit_cost or 0)) or (cost_of(it.product) if it.product else Decimal("0"))
                in_transit += (unit * it.quantity).quantize(CENT)

        t = JournalLine.objects.filter(account=inv_acc).aggregate(d=Sum("debit"), c=Sum("credit"))
        books = (t["d"] or Decimal("0")) - (t["c"] or Decimal("0"))
        books -= old_net                     # compare without earlier adjustments
        if not apply:
            books -= cogs_added
        expected = valuation + in_transit
        diff = (expected - books).quantize(CENT)
        w(f"   Stock on hand (qty x exact cost)          : {valuation:,.2f}")
        w(f"   + orders taken from stock, not invoiced ({n_open}): {in_transit:,.2f}")
        w(f"   = should be in Inventory Asset            : {expected:,.2f}")
        w(f"   Inventory Asset account (before adjustment): {books:,.2f}")
        w(f"   Difference                                : {diff:,.2f}")
        if old_adj and diff == old_net.quantize(CENT) and len(old_adj) == 1:
            w("   the existing rounding adjustment is already correct — nothing to change")
            diff = None
        elif old_adj:
            w(f"   replacing {len(old_adj)} earlier rounding adjustment(s) (net {old_net:,.2f} on Inventory)")
            if apply:
                for je in old_adj:
                    acc._void_entry(je)
        if diff:
            dr, cr = (inv_acc, cogs_acc) if diff > 0 else (cogs_acc, inv_acc)
            amt = abs(diff)
            w(f"   -> one entry 'Inventory rounding adjustment': Dr {dr.name} {amt:,.2f} / Cr {cr.name} {amt:,.2f}")
            if apply:
                acc._entry(timezone.localdate(), "Inventory rounding adjustment (stock value = books)",
                           JournalSource.MANUAL, None, None,
                           [(dr, amt, Decimal("0"), "Inventory rounding adjustment", None, None),
                            (cr, Decimal("0"), amt, "Inventory rounding adjustment", None, None)],
                           reference="INV-ROUNDING")
        elif diff == 0:
            w("   already equal — nothing to post")

        if apply:
            w(self.style.SUCCESS("Done. Stock value and Inventory Asset now agree."))
        else:
            w(self.style.WARNING("Preview only. Run again with --apply to make these changes."))
