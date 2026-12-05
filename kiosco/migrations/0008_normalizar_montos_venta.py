from decimal import Decimal

from django.db import migrations
from django.db.models import F


def normalizar_montos(apps, schema_editor):
    """Ventas historicas: efectivo => todo efectivo; cualquier otro medio (transferencia,
    debito, credito) => todo digital. Asi los reportes anteriores no cambian."""
    Venta = apps.get_model("kiosco", "Venta")
    Venta.objects.filter(metodo_pago="EFECTIVO").update(
        monto_efectivo=F("total"), monto_transferencia=Decimal("0.00")
    )
    Venta.objects.exclude(metodo_pago__in=["EFECTIVO", "MIXTO"]).update(
        monto_efectivo=Decimal("0.00"), monto_transferencia=F("total")
    )


class Migration(migrations.Migration):

    dependencies = [
        ("kiosco", "0007_venta_pago_mixto"),
    ]

    operations = [
        migrations.RunPython(normalizar_montos, migrations.RunPython.noop),
    ]
