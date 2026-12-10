import logging
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.db import transaction
from django.db.models import DecimalField, ExpressionWrapper, F, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .models import DetalleVenta, Mesa, Venta
from .backup_db import respaldar_base_datos
from .excel_caja import cerrar_y_verificar, programar_actualizacion_turno
from .excel_catalogo import actualizar_catalogo_sync
from .models_turnos import Turno

CERO = Decimal("0.00")
logger = logging.getLogger(__name__)


def _monto(raw):
    """Convierte el texto del formulario a Decimal >= 0. Devuelve None si no es válido."""
    try:
        valor = Decimal(str(raw).strip().replace(",", "."))
    except InvalidOperation:
        return None
    if not valor.is_finite() or valor < 0:
        return None
    return valor


def _ventas_del_turno(turno):
    """Ventas cobradas asignadas al turno (venta.turno == turno)."""
    return Venta.objects.filter(estado="COBRADA", turno=turno)


def _resumen_turno(turno):
    """Totales del turno.

    Efectivo = ventas en efectivo. Transferencias = todo lo que no es efectivo
    (transferencia, débito y crédito).
    """
    ventas = _ventas_del_turno(turno)
    totales = ventas.aggregate(
        efectivo=Sum("monto_efectivo"),
        transferencias=Sum("monto_transferencia"),
    )
    efectivo = totales["efectivo"] or CERO
    transferencias = totales["transferencias"] or CERO

    margen = ExpressionWrapper(
        (F("precio_unitario") - F("producto__precio_costo")) * F("cantidad"),
        output_field=DecimalField(max_digits=12, decimal_places=2),
    )
    ganancia = (
        DetalleVenta.objects.filter(venta__in=ventas).aggregate(g=Sum(margen))["g"] or CERO
    )

    return {
        "efectivo": efectivo,
        "transferencias": transferencias,
        "total": efectivo + transferencias,
        "ganancia": ganancia,
        # Arqueo solo en efectivo: inicial + ventas en efectivo (monto_efectivo) - retiros.
        # Las transferencias no entran en el esperado ni en el contado.
        "efectivo_base": turno.efectivo_inicial + efectivo,
        "efectivo_en_cajon": turno.efectivo_inicial + efectivo - turno.efectivo_retirado,
        "efectivo_esperado": turno.efectivo_inicial + efectivo - turno.efectivo_retirado,
        "transferencias_esperadas": transferencias,
    }


def vista_caja_turnos(request):
    turno = Turno.objects.filter(estado="ABIERTO").first()
    ultimo = Turno.objects.filter(estado="CERRADO").order_by("-cerrado_en").first()
    cambio_anterior = ultimo.efectivo_en_caja_cierre if ultimo else CERO

    ahora = timezone.localtime()
    inicio_hoy = ahora.replace(hour=0, minute=0, second=0, microsecond=0)

    # Por defecto se muestran todos los turnos; el filtro por período es opcional.
    rango = request.GET.get("rango", "todos")
    historial = Turno.objects.all()
    if rango == "hoy":
        historial = historial.filter(Q(abierto_en__gte=inicio_hoy) | Q(estado="ABIERTO"))
    elif rango == "semana":
        historial = historial.filter(
            Q(abierto_en__gte=inicio_hoy - timedelta(days=6)) | Q(estado="ABIERTO")
        )
    elif rango == "mes":
        historial = historial.filter(
            Q(abierto_en__gte=inicio_hoy - timedelta(days=29)) | Q(estado="ABIERTO")
        )
    else:
        rango = "todos"

    if ahora.hour < 13:
        turno_sugerido = "MANANA"
    elif ahora.hour < 20:
        turno_sugerido = "TARDE"
    else:
        turno_sugerido = "NOCHE"

    contexto = {
        "turno": turno,
        "ultimo": ultimo,
        "cambio_anterior": cambio_anterior,
        "turnos": historial,
        "rango": rango,
        "nombres": Turno.NOMBRES,
        "turno_sugerido": turno_sugerido,
    }
    if turno:
        contexto.update(_resumen_turno(turno))

    mesas_abiertas = list(Mesa.objects.filter(estado="ABIERTA").prefetch_related("detalles"))
    for m in mesas_abiertas:
        m.total_vis = sum((d.subtotal for d in m.detalles.all()), CERO)
    contexto["mesas_abiertas"] = mesas_abiertas
    contexto["mesas_abiertas_total"] = sum((m.total_vis for m in mesas_abiertas), CERO)

    return render(request, "kiosco/caja_turnos.html", contexto)


@require_GET
def detalle_turno(request, turno_id):
    """Fragmento HTML con los productos vendidos durante un turno (se carga en un modal)."""
    turno = get_object_or_404(Turno, pk=turno_id)
    ventas = _ventas_del_turno(turno)
    items = (
        DetalleVenta.objects.filter(venta__in=ventas)
        .select_related("venta", "producto")
        .order_by("venta__fecha_hora")
    )
    contexto = {"turno": turno, "items": items, **_resumen_turno(turno)}
    return render(request, "kiosco/_turno_detalle.html", contexto)


def _destino_apertura(request):
    """Vuelve a Nueva Venta si el turno se abrió desde ahí (next=caja); si no, a Caja."""
    if request.POST.get("next") == "caja":
        return redirect("kiosco:caja")
    return redirect("kiosco:cierre")


@require_POST
def abrir_turno(request):
    if Turno.objects.filter(estado="ABIERTO").exists():
        messages.warning(request, "Ya hay un turno abierto. Cerralo antes de abrir otro.")
        return _destino_apertura(request)

    nombre = request.POST.get("nombre", "MANANA")
    if nombre not in dict(Turno.NOMBRES):
        nombre = "MANANA"

    inicial = _monto(request.POST.get("efectivo_inicial", ""))
    if inicial is None:
        messages.error(request, "Ingresá un monto válido para el efectivo inicial.")
        return _destino_apertura(request)

    turno = Turno.objects.create(nombre=nombre, efectivo_inicial=inicial)
    programar_actualizacion_turno(turno)
    messages.success(request, "Turno abierto correctamente.")
    return _destino_apertura(request)


@require_POST
def cerrar_turno(request):
    turno = Turno.objects.filter(estado="ABIERTO").first()
    if not turno:
        messages.warning(request, "No hay ningún turno abierto para cerrar.")
        return redirect("kiosco:cierre")

    efectivo_contado = _monto(request.POST.get("efectivo_contado", ""))
    retiro_raw = request.POST.get("efectivo_retirado", "").strip()
    efectivo_retirado = _monto(retiro_raw if retiro_raw != "" else "0")

    if efectivo_contado is None or efectivo_retirado is None:
        messages.error(request, "Ingresá montos válidos (mayores o iguales a 0) en el arqueo.")
        return redirect("kiosco:cierre")

    r = _resumen_turno(turno)
    if efectivo_retirado > r["efectivo_base"]:
        messages.error(request, "El dinero retirado no puede ser mayor al efectivo del turno.")
        return redirect("kiosco:cierre")

    with transaction.atomic():
        turno.cerrado_en = timezone.now()
        # Todo el arqueo es solo efectivo físico; las transferencias se guardan como dato informativo.
        turno.efectivo_retirado = efectivo_retirado
        turno.efectivo_esperado = r["efectivo_base"] - efectivo_retirado
        turno.efectivo_contado = efectivo_contado
        turno.transferencias_esperadas = r["transferencias"]
        turno.transferencias_contadas = CERO
        turno.diferencia = efectivo_contado - turno.efectivo_esperado
        turno.ganancia = r["ganancia"]
        turno.observaciones = request.POST.get("observaciones", "").strip()[:255]
        turno.estado = "CERRADO"
        turno.save()

    # Respaldo en Excel (síncrono): nunca debe impedir el cierre del turno.
    try:
        catalogo_ok = actualizar_catalogo_sync()
        resultado = cerrar_y_verificar(turno)
        if resultado["estado"] == "permiso" or catalogo_ok is False:
            messages.warning(
                request,
                "No se pudo guardar el Excel porque está abierto. "
                "Cerralo para sincronizar el cierre en Drive.",
            )
        elif resultado["estado"] == "ok" and not resultado.get("verificado"):
            messages.warning(
                request,
                "El Excel de caja no coincide con las ventas cobradas del turno. Revisalo.",
            )
    except Exception:
        messages.warning(request, "El turno se cerró, pero no se pudo actualizar el Excel.")

    # Respaldo de la base de datos en Drive: si el disco/red no está disponible solo se avisa.
    try:
        respaldar_base_datos()
    except Exception:
        logger.exception("No se pudo respaldar la base de datos al cerrar el turno")
        messages.info(
            request,
            "El turno se cerró, pero no se pudo respaldar la base de datos en Drive. "
            "Podés reintentar con el botón «Respaldar BD en Drive».",
        )

    messages.success(request, "Turno cerrado correctamente.")
    return redirect("kiosco:cierre")


@require_POST
def respaldar_bd(request):
    """Respaldo manual de db.sqlite3 en Drive (botón de Caja)."""
    try:
        ruta = respaldar_base_datos()
    except Exception:
        logger.exception("Error en el respaldo manual de la base de datos")
        messages.error(
            request,
            "No se pudo respaldar la base de datos. Revisá que la carpeta de Drive esté disponible.",
        )
        return redirect("kiosco:cierre")

    if ruta is None:
        messages.warning(
            request,
            "No hay una carpeta de Google Drive configurada (RUTA_CARPETA_DRIVE en el .env).",
        )
    else:
        messages.success(request, f"Base de datos respaldada en Drive: {ruta.name}")
    return redirect("kiosco:cierre")