from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("orders", "0004_order_tax_mode")]
    operations = [
        migrations.AlterField(
            model_name="orderitem", name="unit_cost",
            field=models.DecimalField(decimal_places=6, default=0, max_digits=16)),
    ]
