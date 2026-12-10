from .models_mesas import Mesa


def mesas_abiertas(request):
    """Cantidad de mesas abiertas, para el badge del menú lateral (disponible en todos los templates)."""
    return {"mesas_abiertas_count": Mesa.objects.filter(estado="ABIERTA").count()}
