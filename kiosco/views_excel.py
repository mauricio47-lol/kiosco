from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from . import excel_caja, excel_catalogo
from .models_turnos import Turno

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def exportar_excel_stock(request):
    nombre = f"Catalogo_Kiosco_{timezone.localdate():%Y-%m-%d}.xlsx"
    resp = HttpResponse(excel_catalogo.exportar_bytes(), content_type=XLSX)
    resp["Content-Disposition"] = f'attachment; filename="{nombre}"'
    return resp


@require_GET
def exportar_excel_turno(request, turno_id):
    """Descarga el Control de Caja de un turno (abierto o cerrado), armado en memoria desde la BD."""
    turno = get_object_or_404(Turno, pk=turno_id)
    resp = HttpResponse(excel_caja.exportar_turno_bytes(turno), content_type=XLSX)
    resp["Content-Disposition"] = f'attachment; filename="{excel_caja.nombre_archivo_turno(turno)}"'
    return resp


@require_POST
def importar_excel_stock(request):
    archivo = request.FILES.get("archivo")
    if not archivo:
        messages.error(request, "Seleccioná un archivo .xlsx para importar.")
        return redirect("kiosco:stock")
    try:
        filas = excel_catalogo.leer_filas(archivo)  # valida ANTES de tocar la BD
    except excel_catalogo.FormatoInvalido as exc:
        messages.error(
            request,
            "El archivo no corresponde al formato exportado por el sistema. "
            f"({exc}) No se modificó ningún dato.",
        )
        return redirect("kiosco:stock")
    try:
        creados, actualizados, omitidos = excel_catalogo.importar_filas(filas)
    except Exception as exc:  # la transacción revierte todo: no queda nada a medias
        messages.error(request, f"No se pudo importar: {exc}. No se modificó ningún dato.")
        return redirect("kiosco:stock")
    excel_catalogo.programar_actualizacion_catalogo()
    messages.success(
        request,
        f"Importación lista: {creados} creados, {actualizados} actualizados"
        + (f", {omitidos} filas omitidas." if omitidos else "."),
    )
    return redirect("kiosco:stock")
