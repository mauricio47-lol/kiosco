from django.contrib import messages
from django.db.models import Prefetch
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from .models_mesas import DetalleMesa, Mesa

NOMBRES_RAPIDOS = ["Mesa 1", "Mesa 2", "Mesa 3", "Mesa 4"]
PREVIEW_ITEMS = 3


def vista_mesas(request):
    """Tablero con todas las mesas abiertas, de la más antigua a la más nueva."""
    mesas = list(
        Mesa.objects.filter(estado="ABIERTA")
        .order_by("abierta_en")
        .prefetch_related(
            Prefetch(
                "detalles",
                queryset=DetalleMesa.objects.select_related("producto").order_by("-agregado_en"),
                to_attr="detalles_recientes",
            )
        )
    )
    for m in mesas:
        lineas = m.detalles_recientes  # ya vienen de la más nueva a la más vieja
        m.total_vis = sum((d.subtotal for d in lineas), 0)
        m.items_vis = sum(d.cantidad for d in lineas)
        m.preview = lineas[:PREVIEW_ITEMS]
        m.mas_items = max(0, len(lineas) - PREVIEW_ITEMS)

    abiertas = {m.nombre.lower() for m in mesas}
    rapidas = [{"nombre": n, "abierta": n.lower() in abiertas} for n in NOMBRES_RAPIDOS]
    return render(request, "kiosco/mesas.html", {"mesas": mesas, "rapidas": rapidas})


@require_POST
def abrir_mesa(request):
    nombre = " ".join((request.POST.get("nombre") or "").split())[:60]
    if not nombre:
        messages.error(request, "Escribí un nombre para la mesa.")
        return redirect("kiosco:mesas")

    existente = Mesa.objects.filter(estado="ABIERTA", nombre__iexact=nombre).first()
    if existente:
        messages.info(request, f"'{existente.nombre}' ya está abierta.")
        return redirect("kiosco:mesas")

    mesa = Mesa.objects.create(nombre=nombre)
    messages.success(request, f"Se abrió '{mesa.nombre}'.")
    return redirect("kiosco:mesa_detalle", pk=mesa.pk)
