import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("kiosco", "0005_producto_unidades_por_bulto"),
    ]

    operations = [
        migrations.AddField(
            model_name="producto",
            name="es_combo",
            field=models.BooleanField(default=False, verbose_name="Es combo"),
        ),
        migrations.AddField(
            model_name="producto",
            name="fecha_vencimiento_combo",
            field=models.DateField(blank=True, null=True, verbose_name="Vencimiento del combo (opcional)"),
        ),
        migrations.CreateModel(
            name="ComboItem",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("cantidad", models.PositiveIntegerField(default=1)),
                (
                    "combo",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="items_combo",
                        to="kiosco.producto",
                    ),
                ),
                (
                    "producto",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="en_combos",
                        to="kiosco.producto",
                    ),
                ),
            ],
            options={
                "unique_together": {("combo", "producto")},
            },
        ),
    ]
