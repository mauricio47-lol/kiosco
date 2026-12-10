import json

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .combos_utils import (
    consumo_de_detalle,
    descontar_consumo,
    devolver_parte_detalle,
    items_combo_json,
    productos_para_caja,
    resolver_consumo,
    texto_variante,
)
from .excel_catalogo import programar_actualizacion_catalogo
from .models import MovimientoStock, Producto
from .models_mesas import DetalleMesa, Mesa
from .models_turnos import Turno


# ------------------------------------------------------------------ stock
def _descontar_stock(mesa, producto, cantidad):
    """Descuenta el stock de un producto simple en el momento de servir (dentro de atomic)."""
    p = Producto.objects.select_for_update().get(pk=producto.pk)
    if p.stock_actual < cantidad:
        raise ValueError(f"Stock insuficiente para '{p.nombre}' (disponible: {p.stock_actual}).")
    Producto.objects.filter(pk=p.pk).update(
        stock_actual=F("stock_actual") - cantidad,
        updated_at=timezone.now(),
    )
    MovimientoStock.objects.create(
        producto=p,
        tipo="VENTA",
        cantidad_delta=-cantidad,
        observacion=f"{mesa.nombre} (consumo)"[:200],
    )


def _devolver_stock(mesa, producto, cantidad, motivo):
    """Devuelve stock de un producto simple (línea quitada por error / mesa vaciada)."""
    Producto.objects.filter(pk=producto.pk).update(
        stock_actual=F("stock_actual") + cantidad,
        updated_at=timezone.now(),
    )
    MovimientoStock.objects.create(
        producto=producto,
        tipo="INGRESO",
        cantidad_delta=cantidad,
        observacion=f"{mesa.nombre} ({motivo})"[:200],
    )


def _mesa_abierta(pk):
    """Mesa bloqueada para modificar; error si ya fue cerrada. Dentro de transaction.atomic()."""
    mesa = get_object_or_404(Mesa.objects.select_for_update(), pk=pk)
    if mesa.estado != "ABIERTA":
        raise ValueError("La mesa ya está cerrada.")
    return mesa


def _agregar(mesa, producto, cantidad, elegidas=None, consumo=None):
    """Crea una línea NUEVA (con su hora) y descuenta el stock. Dentro de transaction.atomic().
    Combos: descuenta los sabores elegidos (o `consumo` ya resuelto al repetir una ronda)."""
    if cantidad <= 0:
        raise ValueError("La cantidad tiene que ser mayor a 0.")
    if producto.combo_vencido:
        raise ValueError(f"El combo '{producto.nombre}' está vencido.")
    if producto.es_combo:
        if consumo is None:
            consumo = resolver_consumo(producto, cantidad, elegidas)
        else:
            consumo = [dict(f) for f in consumo]
            for f in consumo:
                if not Producto.objects.filter(pk=f["producto_id"], activo=True).exists():
                    raise ValueError(f"'{f['nombre']}' ya no está activo.")
        descontar_consumo(consumo, "VENTA", f"{mesa.nombre} (consumo, combo {producto.nombre})")
        variante = texto_variante(consumo)
    else:
        disponible = producto.stock_disponible
        if disponible < cantidad:
            raise ValueError(f"Stock insuficiente para '{producto.nombre}' (disponible: {disponible}).")
        _descontar_stock(mesa, producto, cantidad)
        consumo, variante = [], ""
    return DetalleMesa.objects.create(
        mesa=mesa,
        producto=producto,
        cantidad=cantidad,
        precio_unitario=producto.precio_venta,
        subtotal=producto.precio_venta * cantidad,
        opciones_combo_json=consumo,
        detalle_variante=variante,
    )


def _nombre_linea(d):
    return d.producto.nombre + (f" ({d.detalle_variante})" if d.detalle_variante else "")


# ------------------------------------------------------------------ estado (JSON)
def estado_mesa(mesa):
    """Foto completa de la mesa para la pantalla (líneas, total, última ronda y stock en vivo)."""
    detalles = list(mesa.detalles.select_related("producto").order_by("agregado_en"))
    total = sum((d.subtotal for d in detalles), 0)
    items = [
        {
            "id": str(d.id),
            "producto_id": str(d.producto_id),
            "nombre": _nombre_linea(d),
            "variante": d.detalle_variante,
            "cantidad": d.cantidad,
            "precio_unitario": float(d.precio_unitario),
            "subtotal": float(d.subtotal),
            "hora": timezone.localtime(d.agregado_en).strftime("%H:%M"),
        }
        for d in detalles
    ]
    ultima = None
    if detalles:
        u = detalles[-1]
        ultima = {"producto_id": str(u.producto_id), "nombre": _nombre_linea(u), "cantidad": u.cantidad}
    return {
        "ok": True,
        "id": str(mesa.pk),
        "nombre": mesa.nombre,
        "abierta_hora": timezone.localtime(mesa.abierta_en).strftime("%H:%M"),
        "total": f"{total:.2f}",
        "total_num": float(total),
        "cantidad_items": sum(d.cantidad for d in detalles),
        "items": items,
        "ultima": ultima,
        # Productos y combos vigentes con su disponibilidad actual (un id ausente = no disponible)
        "stocks": {str(p.id): p.stock_actual for p in productos_para_caja()},
    }


def _error(mensaje, status=400):
    return JsonResponse({"ok": False, "error": mensaje}, status=status)


# ------------------------------------------------------------------ pantalla
def vista_mesa_detalle(request, pk):
    mesa = get_object_or_404(Mesa, pk=pk)
    if mesa.estado != "ABIERTA":
        messages.info(request, f"'{mesa.nombre}' ya está cerrada.")
        return redirect("kiosco:mesas")

    productos = productos_para_caja()  # activos + combos vigentes
    catalogo_json = [
        {
            "id": str(p.id),
            "codigo": p.codigo_barras or "",
            "nombre": p.nombre,
            "categoria": p.categoria.nombre if p.categoria else "General",
            "precio": float(p.precio_venta),
            "stock": p.stock_actual,
            "minimo": p.stock_minimo,
            "combo": p.es_combo,
            "items_combo": items_combo_json(p),
        }
        for p in productos
    ]
    return render(
        request,
        "kiosco/mesa_detalle.html",
        {
            "mesa": mesa,
            "productos": productos,
            "catalogo_json": catalogo_json,
            "estado_inicial": estado_mesa(mesa),
            "turno_abierto": Turno.objects.filter(estado="ABIERTO").first(),
        },
    )


# ------------------------------------------------------------------ acciones (AJAX)
@require_POST
def agregar_item(request, pk):
    try:
        cantidad = int(request.POST.get("cantidad", "1") or "1")
        crudo = request.POST.get("opciones", "")
        try:
            elegidas = json.loads(crudo) if crudo else []
        except json.JSONDecodeError:
            raise ValueError("No se pudieron leer los sabores elegidos.")
        with transaction.atomic():
            mesa = _mesa_abierta(pk)
            producto = Producto.objects.select_for_update().get(
                pk=request.POST.get("producto", ""), activo=True
            )
            _agregar(mesa, producto, cantidad, elegidas)
    except Producto.DoesNotExist:
        return _error("El producto ya no está disponible.")
    except (ValueError, ValidationError) as e:
        return _error(str(e) if isinstance(e, ValueError) else "Producto inválido.")
    programar_actualizacion_catalogo()
    return JsonResponse(estado_mesa(mesa))


@require_POST
def quitar_linea(request, pk):
    """Resta unidades (o quita toda la línea) y devuelve el stock al instante."""
    try:
        with transaction.atomic():
            mesa = _mesa_abierta(pk)
            detalle = DetalleMesa.objects.select_related("producto").filter(
                pk=request.POST.get("detalle", ""), mesa=mesa
            ).first()
            if detalle is None:
                raise ValueError("Esa línea ya no está en la mesa.")
            crudo = (request.POST.get("cantidad") or "").strip()
            n = detalle.cantidad if crudo == "" else int(crudo)
            if n < 1 or n > detalle.cantidad:
                raise ValueError("Cantidad inválida.")
            restante, variante = None, ""
            if detalle.producto.es_combo:
                # Se devuelve exactamente a los productos/sabores guardados en la línea
                restante, variante = devolver_parte_detalle(
                    detalle, n, "INGRESO", f"{mesa.nombre} (devolución)"
                )
            else:
                producto = Producto.objects.select_for_update().get(pk=detalle.producto_id)
                _devolver_stock(mesa, producto, n, "devolución")
            if n == detalle.cantidad:
                detalle.delete()
            else:
                detalle.cantidad -= n
                detalle.subtotal = detalle.precio_unitario * detalle.cantidad
                campos = ["cantidad", "subtotal"]
                if restante is not None:
                    detalle.opciones_combo_json = restante
                    detalle.detalle_variante = variante
                    campos += ["opciones_combo_json", "detalle_variante"]
                detalle.save(update_fields=campos)
    except (ValueError, ValidationError) as e:
        return _error(str(e) if isinstance(e, ValueError) else "Línea inválida.")
    programar_actualizacion_catalogo()
    return JsonResponse(estado_mesa(mesa))


@require_POST
def repetir_ultima_ronda(request, pk):
    """Vuelve a cargar el mismo producto y cantidad (y sabores) de la última línea."""
    try:
        with transaction.atomic():
            mesa = _mesa_abierta(pk)
            ultima = mesa.detalles.select_related("producto").order_by("-agregado_en").first()
            if ultima is None:
                raise ValueError("La mesa todavía no tiene ítems para repetir.")
            producto = Producto.objects.select_for_update().get(pk=ultima.producto_id)
            if not producto.activo:
                raise ValueError(f"'{producto.nombre}' ya no está activo.")
            consumo = consumo_de_detalle(ultima) if producto.es_combo else None
            _agregar(mesa, producto, ultima.cantidad, consumo=consumo)
    except ValueError as e:
        return _error(str(e))
    programar_actualizacion_catalogo()
    return JsonResponse(estado_mesa(mesa))


@require_POST
def cancelar_mesa(request, pk):
    """Elimina la mesa si está vacía; con vaciar=1 devuelve el stock de todos sus ítems y la elimina."""
    from django.urls import reverse

    try:
        with transaction.atomic():
            mesa = _mesa_abierta(pk)
            detalles = list(mesa.detalles.select_related("producto"))
            if detalles and request.POST.get("vaciar") != "1":
                raise ValueError("La mesa tiene consumos: vaciala para cancelarla.")
            for d in detalles:
                if d.producto.es_combo:
                    devolver_parte_detalle(d, d.cantidad, "INGRESO", f"{mesa.nombre} (mesa cancelada)")
                else:
                    producto = Producto.objects.select_for_update().get(pk=d.producto_id)
                    _devolver_stock(mesa, producto, d.cantidad, "mesa cancelada")
            nombre = mesa.nombre
            mesa.delete()
    except ValueError as e:
        return _error(str(e))
    programar_actualizacion_catalogo()
    messages.info(request, f"Se canceló '{nombre}'.")
    return JsonResponse({"ok": True, "redirect": reverse("kiosco:mesas")})
