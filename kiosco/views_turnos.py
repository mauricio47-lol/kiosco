from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.db import transaction
from django.db.models import DecimalField, ExpressionWrapper, F, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import DetalleVenta, Venta
from .models_turnos import Turno

CERO = Decimal("0.00")


def _monto(raw):
    """Convierte el texto del formulario a Decimal >= 0. Devuelve None si no es válido."""
    try:
        valor = Decimal(str(raw).strip().replace(",", "."))
    except InvalidOperation:
        return None
    if not valor.is_finite() or valor < 0:
        return None
    return valor


def _resumen_turno(turno):
    """Ventas cobradas entre la apertura y el cierre (o ahora, si sigue abierto).

    Efectivo = ventas en efectivo. Transferencias = todo lo que no es efectivo
    (transferencia, débito y crédito).
    """
    fin = turno.cerrado_en or timezone.now()
    ventas = Venta.objects.filter(
        estado="COBRADA",
        fecha_hora__gte=turno.abierto_en,
        fecha_hora__lte=fin,
    )
    totales = ventas.aggregate(
        efectivo=Sum("total", filter=Q(metodo_pago="EFECTIVO")),
        transferencias=Sum("total", filter=~Q(metodo_pago="EFECTIVO")),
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
        "efectivo_en_cajon": turno.efectivo_inicial + efectivo,
        "efectivo_esperado": turno.efectivo_inicial + efectivo,
        "transferencias_esperadas": transferencias,
    }


def vista_caja_turnos(request):
    turno = Turno.objects.filter(estado="ABIERTO").first()
    ultimo = Turno.objects.filter(estado="CERRADO").order_by("-cerrado_en").first()
    cambio_anterior = ultimo.efectivo_contado if ultimo else CERO

    ahora = timezone.localtime()
    inicio_hoy = ahora.replace(hour=0, minute=0, second=0, microsecond=0)
    rango = request.GET.get("rango", "hoy")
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
        "turnos": historial[:50],
        "rango": rango,
        "nombres": Turno.NOMBRES,
        "turno_sugerido": turno_sugerido,
    }
    if turno:
        contexto.update(_resumen_turno(turno))

    return render(request, "kiosco/caja_turnos.html", contexto)


@require_POST
def abrir_turno(request):
    if Turno.objects.filter(estado="ABIERTO").exists():
        messages.warning(request, "Ya hay un turno abierto. Cerralo antes de abrir otro.")
        return redirect("kiosco:cierre")

    nombre = request.POST.get("nombre", "MANANA")
    if nombre not in dict(Turno.NOMBRES):
        nombre = "MANANA"

    inicial = _monto(request.POST.get("efectivo_inicial", ""))
    if inicial is None:
        messages.error(request, "Ingresá un monto válido para el efectivo inicial.")
        return redirect("kiosco:cierre")

    Turno.objects.create(nombre=nombre, efectivo_inicial=inicial)
    messages.success(request, "Turno abierto correctamente.")
    return redirect("kiosco:cierre")


@require_POST
def cerrar_turno(request):
    turno = Turno.objects.filter(estado="ABIERTO").first()
    if not turno:
        messages.warning(request, "No hay ningún turno abierto para cerrar.")
        return redirect("kiosco:cierre")

    efectivo_contado = _monto(request.POST.get("efectivo_contado", ""))
    transferencias_contadas = _monto(request.POST.get("transferencias_contadas", ""))
    if efectivo_contado is None or transferencias_contadas is None:
        messages.error(request, "Ingresá montos válidos (mayores o iguales a 0) en el arqueo.")
        return redirect("kiosco:cierre")

    with transaction.atomic():
        turno.cerrado_en = timezone.now()
        r = _resumen_turno(turno)
        turno.efectivo_esperado = r["efectivo_esperado"]
        turno.transferencias_esperadas = r["transferencias_esperadas"]
        turno.efectivo_contado = efectivo_contado
        turno.transferencias_contadas = transferencias_contadas
        turno.diferencia = (efectivo_contado + transferencias_contadas) - (
            r["efectivo_esperado"] + r["transferencias_esperadas"]
        )
        turno.ganancia = r["ganancia"]
        turno.observaciones = request.POST.get("observaciones", "").strip()[:255]
        turno.estado = "CERRADO"
        turno.save()

    messages.success(request, "Turno cerrado correctamente.")
    return redirect("kiosco:cierre")
