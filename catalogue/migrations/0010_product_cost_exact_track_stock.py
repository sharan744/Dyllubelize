"""Exact (6-decimal) product cost, and stock tracking on for every product."""
from django.db import migrations, models


def forwards(apps, schema_editor):
    Product = apps.get_model("catalogue", "Product")
    for p in Product.objects.all().only("id", "cost_price", "track_stock"):
        Product.objects.filter(pk=p.pk).update(cost_exact=p.cost_price or 0, track_stock=True)


class Migration(migrations.Migration):
    dependencies = [("catalogue", "0009_product_taxable")]
    operations = [
        migrations.AddField(
            model_name="product", name="cost_exact",
            field=models.DecimalField(decimal_places=6, default=0, editable=False, max_digits=16)),
        migrations.AlterField(
            model_name="product", name="track_stock",
            field=models.BooleanField(default=True)),
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
