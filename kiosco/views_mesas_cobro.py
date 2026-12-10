from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect
from django.utils import timezone
from django.views.decorators.http import require_POST

from .combos_utils import parte_proporcional, sumar_consumos, texto_variante
from .excel_caja import programar_actualizacion_por_venta
from .models import DetalleVenta, Venta
from .models_turnos import Turno
from .pago_mixto import parsear_montos_mixto
from .views_mesas_detalle import _mesa_abierta

METODOS_MESA = ("EFECTIVO", "TRANSFERENCIA", "MIXTO")
CENT = Decimal("0.01")


def _turno_abierto():
    turno = Turno.objects.filter(estado="ABIERTO").order_by("-abierto_en").first()
    if turno is None:
        raise ValueError("No hay ningún turno abierto. Abrí un turno en Caja / Cierre antes de cobrar.")
    return turno


def _preparar_pago(request, total):
    """(metodo, monto_efectivo, monto_transferencia). En MIXTO valida contra el total; si no, None."""
    metodo = request.POST.get("metodo_pago", "")
    if metodo not in METODOS_MESA:
        raise ValueError("Elegí una forma de pago.")
    if metodo == "MIXTO":
        ef, tr = parsear_montos_mixto(
            request.POST.get("monto_efectivo"), request.POST.get("monto_transferencia"), total
        )
        return metodo, ef, tr
    return metodo, None, None


def _verificar_total_visto(request, total):
    """Si la cuenta cambió mientras se abría el cobro, se frena para no cobrar un monto distinto."""
    crudo = (request.POST.get("total_visto") or "").strip()
    if not crudo:
        return
    try:
        visto = Decimal(crudo.replace(",", ".")).quantize(CENT)
    except (InvalidOperation, ValueError):
        return
    if visto != total.quantize(CENT):
        raise ValueError("La cuenta cambió mientras la cobrabas. Revisá el total y volvé a intentar.")


def _crear_venta(turno, metodo, ef, tr, total, referencia, lineas):
    """Venta COBRADA con sus DetalleVenta (agrupados por producto y precio). NO toca el stock:
    ya se descontó al cargar cada ronda en la mesa. lineas: [(DetalleMesa, cantidad_a_cobrar)]."""
    venta = Venta(
        turno=turno,
        metodo_pago=metodo,
        estado="COBRADA",
        total=total,
        observacion=referencia[:200],
    )
    if metodo == "MIXTO":
        venta.monto_efectivo, venta.monto_transferencia = ef, tr
    venta.save()

    agrupado = {}
    for d, n in lineas:
        # Combos: la parte de los sabores que corresponde a las unidades cobradas
        consumo = parte_proporcional(d.opciones_combo_json, d.cantidad, n) if d.opciones_combo_json else []
        clave = (d.producto_id, d.precio_unitario, texto_variante(consumo))
        cant, sub, listas = agrupado.get(clave, (0, Decimal("0.00"), []))
        listas.append(consumo)
        agrupado[clave] = (cant + n, sub + d.precio_unitario * n, listas)
    for (producto_id, precio, _variante), (cant, sub, listas) in agrupado.items():
        total_consumo = sumar_consumos(listas)
        DetalleVenta.objects.create(
            venta=venta,
            producto_id=producto_id,
            cantidad=cant,
            precio_unitario=precio,
            subtotal=sub,
            opciones_combo_json=total_consumo,
            detalle_variante=texto_variante(total_consumo),
        )
    return venta


def _cerrar(mesa):
    mesa.estado = "CERRADA"
    mesa.cerrada_en = timezone.now()
    mesa.save(update_fields=["estado", "cerrada_en"])


@require_POST
def cobrar_mesa(request, pk):
    """Cobro total: una Venta con todo lo de la mesa y la mesa queda CERRADA."""
    try:
        with transaction.atomic():
            mesa = _mesa_abierta(pk)
            turno = _turno_abierto()
            detalles = list(mesa.detalles.select_related("producto"))
            if not detalles:
                raise ValueError("La mesa no tiene consumos para cobrar.")
            total = sum((d.subtotal for d in detalles), Decimal("0.00"))
            _verificar_total_visto(request, total)
            metodo, ef, tr = _preparar_pago(request, total)
            venta = _crear_venta(turno, metodo, ef, tr, total, mesa.nombre, [(d, d.cantidad) for d in detalles])
            _cerrar(mesa)
    except ValueError as e:
        messages.error(request, f"No se pudo cobrar la mesa: {e}")
        return redirect("kiosco:mesa_detalle", pk=pk)

    programar_actualizacion_por_venta(venta)  # Excel CONTROL DE CAJA del turno
    messages.success(request, f"{mesa.nombre} cobrada por $ {total:.2f} ({venta.get_metodo_pago_display()}).")
    return redirect("kiosco:mesas")


@require_POST
def cobrar_parcial(request, pk):
    """Cobra solo los ítems/cantidades elegidos. La mesa sigue abierta con el resto,
    salvo que se salden todos los ítems: ahí se cierra sola."""
    try:
        with transaction.atomic():
            mesa = _mesa_abierta(pk)
            turno = _turno_abierto()
            detalles = list(mesa.detalles.select_related("producto"))
            seleccion = []
            for d in detalles:
                crudo = (request.POST.get(f"cant_{d.id}") or "0").strip() or "0"
                try:
                    n = int(crudo)
                except ValueError:
                    raise ValueError(f"Cantidad inválida para {d.producto.nombre}.")
                if n < 0 or n > d.cantidad:
                    raise ValueError(f"Cantidad inválida para {d.producto.nombre}: la cuenta cambió, revisala.")
                if n:
                    seleccion.append((d, n))
            if not seleccion:
                raise ValueError("Elegí al menos un ítem para cobrar ahora.")

            total = sum((d.precio_unitario * n for d, n in seleccion), Decimal("0.00"))
            metodo, ef, tr = _preparar_pago(request, total)
            venta = _crear_venta(turno, metodo, ef, tr, total, f"{mesa.nombre} (pago parcial)", seleccion)

            # Lo cobrado sale de la mesa SIN devolver stock: ya fue consumido y pagado
            for d, n in seleccion:
                if n == d.cantidad:
                    d.delete()
                else:
                    restante = (
                        parte_proporcional(d.opciones_combo_json, d.cantidad, d.cantidad - n)
                        if d.opciones_combo_json else []
                    )
                    d.cantidad -= n
                    d.subtotal = d.precio_unitario * d.cantidad
                    d.opciones_combo_json = restante
                    d.detalle_variante = texto_variante(restante)
                    d.save(update_fields=["cantidad", "subtotal", "opciones_combo_json", "detalle_variante"])

            saldada = not mesa.detalles.exists()
            if saldada:
                _cerrar(mesa)
    except ValueError as e:
        messages.error(request, f"No se pudo registrar el pago parcial: {e}")
        return redirect("kiosco:mesa_detalle", pk=pk)

    programar_actualizacion_por_venta(venta)
    if saldada:
        messages.success(request, f"Se saldó la cuenta de {mesa.nombre} (último pago $ {total:.2f}); la mesa se cerró.")
        return redirect("kiosco:mesas")
    messages.success(request, f"Pago parcial de $ {total:.2f} registrado ({venta.get_metodo_pago_display()}). La mesa sigue abierta.")
    return redirect("kiosco:mesa_detalle", pk=pk)
