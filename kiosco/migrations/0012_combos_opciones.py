import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("kiosco", "0011_venta_observacion"),
    ]

    operations = [
        migrations.AlterUniqueTogether(name="comboitem", unique_together=set()),
        migrations.AlterField(
            model_name="comboitem",
            name="producto",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="en_combos",
                to="kiosco.producto",
            ),
        ),
        migrations.AddField(
            model_name="comboitem",
            name="etiqueta_grupo",
            field=models.CharField(blank=True, default="", max_length=80),
        ),
        migrations.AddField(
            model_name="comboitem",
            name="productos_opciones",
            field=models.ManyToManyField(blank=True, related_name="en_items_combo", to="kiosco.producto"),
        ),
        migrations.AddField(
            model_name="detalleventa",
            name="opciones_combo_json",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="detalleventa",
            name="detalle_variante",
            field=models.CharField(blank=True, default="", max_length=250),
        ),
        migrations.AddField(
            model_name="detallemesa",
            name="opciones_combo_json",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="detallemesa",
            name="detalle_variante",
            field=models.CharField(blank=True, default="", max_length=250),
        ),
    ]
