import django.db.models.deletion
from django.db import migrations, models
from django.utils import timezone


def asociar_ventas_a_turnos(apps, schema_editor):
    """Ventas históricas: se asocian al turno cuyo rango abierto_en..cerrado_en las contiene."""
    Venta = apps.get_model("kiosco", "Venta")
    Turno = apps.get_model("kiosco", "Turno")
    for turno in Turno.objects.order_by("abierto_en"):
        fin = turno.cerrado_en or timezone.now()
        Venta.objects.filter(
            turno__isnull=True,
            fecha_hora__gte=turno.abierto_en,
            fecha_hora__lte=fin,
        ).update(turno=turno)


class Migration(migrations.Migration):

    dependencies = [
        ("kiosco", "0008_normalizar_montos_venta"),
    ]

    operations = [
        migrations.AddField(
            model_name="venta",
            name="turno",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="ventas",
                to="kiosco.turno",
            ),
        ),
        migrations.RunPython(asociar_ventas_a_turnos, migrations.RunPython.noop),
    ]
