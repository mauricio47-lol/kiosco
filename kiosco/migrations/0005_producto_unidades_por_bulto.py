from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('kiosco', '0004_turno_efectivo_retirado_alter_producto_codigo_barras'),
    ]

    operations = [
        migrations.AddField(
            model_name='producto',
            name='unidades_por_bulto',
            field=models.PositiveIntegerField(default=1, verbose_name='Unidades por caja/bulto'),
        ),
    ]
