import django.utils.timezone
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("kiosco", "0002_cierrecaja_movimientocaja"),
    ]

    operations = [
        migrations.CreateModel(
            name="Turno",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("nombre", models.CharField(choices=[("MANANA", "Mañana"), ("TARDE", "Tarde"), ("NOCHE", "Noche")], default="MANANA", max_length=10)),
                ("estado", models.CharField(choices=[("ABIERTO", "Abierto"), ("CERRADO", "Cerrado")], default="ABIERTO", max_length=10)),
                ("abierto_en", models.DateTimeField(default=django.utils.timezone.now)),
                ("cerrado_en", models.DateTimeField(blank=True, null=True)),
                ("efectivo_inicial", models.DecimalField(decimal_places=2, default=0, max_digits=10)),
                ("efectivo_esperado", models.DecimalField(decimal_places=2, default=0, max_digits=10)),
                ("transferencias_esperadas", models.DecimalField(decimal_places=2, default=0, max_digits=10)),
                ("efectivo_contado", models.DecimalField(decimal_places=2, default=0, max_digits=10)),
                ("transferencias_contadas", models.DecimalField(decimal_places=2, default=0, max_digits=10)),
                ("diferencia", models.DecimalField(decimal_places=2, default=0, max_digits=10)),
                ("ganancia", models.DecimalField(decimal_places=2, default=0, max_digits=10)),
                ("observaciones", models.CharField(blank=True, max_length=255)),
            ],
            options={
                "ordering": ["-abierto_en"],
            },
        ),
    ]
