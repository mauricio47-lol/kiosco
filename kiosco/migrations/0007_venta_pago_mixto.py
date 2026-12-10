from decimal import Decimal

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("kiosco", "0006_combos"),
    ]

    operations = [
        migrations.AddField(
            model_name="venta",
            name="monto_efectivo",
            field=models.DecimalField(decimal_places=2, default=Decimal("0.00"), max_digits=12),
        ),
        migrations.AddField(
            model_name="venta",
            name="monto_transferencia",
            field=models.DecimalField(decimal_places=2, default=Decimal("0.00"), max_digits=12),
        ),
        migrations.AlterField(
            model_name="venta",
            name="metodo_pago",
            field=models.CharField(
                choices=[
                    ("EFECTIVO", "Efectivo"),
                    ("TRANSFERENCIA", "Transferencia"),
                    ("DEBITO", "Débito"),
                    ("CREDITO", "Crédito"),
                    ("MIXTO", "Mixto (Efectivo + Transf.)"),
                ],
                default="EFECTIVO",
                max_length=20,
            ),
        ),
    ]
