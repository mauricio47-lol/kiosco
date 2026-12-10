from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("kiosco", "0010_mesas"),
    ]

    operations = [
        migrations.AddField(
            model_name="venta",
            name="observacion",
            field=models.CharField(blank=True, default="", max_length=200),
        ),
    ]
