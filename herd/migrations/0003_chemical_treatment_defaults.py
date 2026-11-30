from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("herd", "0002_inventory_feed_unit")]

    operations = [
        migrations.AddField(
            model_name="inventory", name="whp_days",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="inventory", name="esi_days",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="inventory", name="dose_per_head",
            field=models.DecimalField(blank=True, decimal_places=12, max_digits=30, null=True),
        ),
    ]
