from django.db import migrations


def copiar_producto_a_opciones(apps, schema_editor):
    """Cada renglón existente pasa a tener su producto como única opción (100 % compatible)."""
    ComboItem = apps.get_model("kiosco", "ComboItem")
    for item in ComboItem.objects.exclude(producto__isnull=True):
        item.productos_opciones.add(item.producto_id)


def revertir(apps, schema_editor):
    ComboItem = apps.get_model("kiosco", "ComboItem")
    for item in ComboItem.objects.filter(producto__isnull=True):
        primero = item.productos_opciones.first()
        if primero is not None:
            item.producto = primero
            item.save(update_fields=["producto"])


class Migration(migrations.Migration):

    dependencies = [
        ("kiosco", "0012_combos_opciones"),
    ]

    operations = [
        migrations.RunPython(copiar_producto_a_opciones, revertir),
    ]
