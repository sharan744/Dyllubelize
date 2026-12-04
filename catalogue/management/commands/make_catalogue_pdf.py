"""Pre-build the full product catalogue PDF (with and without prices) so the
first download is instant. Safe to run any time; also prepares the small
photos the PDF uses.

    python manage.py make_catalogue_pdf
"""
import time

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Build the full catalogue PDFs (with and without prices)."

    def handle(self, *args, **opts):
        import os
        from catalogue.pdf_catalogue import build_catalogue_pdf
        for layout, prices in (("grid", True), ("grid", False), ("detailed", True), ("detailed", False)):
            t = time.time()
            path = build_catalogue_pdf(None, with_prices=prices, layout=layout)
            mb = os.path.getsize(path) / 1024 / 1024
            self.stdout.write(self.style.SUCCESS(
                f"{layout.title()} {'with' if prices else 'without'} prices: {mb:.1f} MB in {time.time() - t:.0f}s  ({path})"))
