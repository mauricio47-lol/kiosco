"""Utilidades de combos / promociones.

Un combo es un Producto con es_combo=True: no tiene stock propio, se arma con productos
reales del inventario (ComboItem) y al venderse descuenta el stock de sus componentes.
"""
from django.db.models import F
from django.utils import timezone

from .models import DetalleVenta, MovimientoStock, Producto


def _anotar(p):
    """Agrega a la instancia (solo en memoria) los datos que usa la pantalla de Productos."""
    if p.es_combo:
        p.stock_vis = p.stock_disponible
        p.detalle_combo = " + ".join(
            f"{i.cantidad}x {i.producto.nombre}" for i in p.items_combo.all()
        )
    else:
        p.stock_vis = p.stock_actual
        p.detalle_combo = ""
    p.es_sin = p.stock_vis <= 0
    p.es_bajo = (not p.es_sin) and p.stock_vis <= p.stock_minimo
    return p


def productos_activos_con_estado():
    """Productos y combos activos, con stock visible y estado (sin stock / bajo / ok).
    Para los combos el estado considera stock_disponible y combo_vencido."""
    qs = (
        Producto.objects.filter(activo=True)
        .select_related("categoria")
        .prefetch_related("items_combo__producto")
    )
    return [_anotar(p) for p in qs]


def resumen_stock():
    simples = Producto.objects.filter(activo=True, es_combo=False)
    total = simples.count()
    bajo = simples.filter(stock_actual__gt=0, stock_actual__lte=F("stock_minimo")).count()
    sin_stock = simples.filter(stock_actual__lte=0).count()
    combos = Producto.objects.filter(activo=True, es_combo=True).prefetch_related(
        "items_combo__producto"
    )
    for c in combos:
        total += 1
        disponible = c.stock_disponible
        if disponible <= 0:
            sin_stock += 1
        elif disponible <= c.stock_minimo:
            bajo += 1
    return {"total": total, "bajo": bajo, "sin_stock": sin_stock}


def productos_para_caja():
    """Catalogo de Caja: productos activos + combos vigentes.
    En los combos, stock_actual se reemplaza (solo en memoria, no se guarda) por stock_disponible."""
    qs = (
        Producto.objects.filter(activo=True)
        .select_related("categoria")
        .prefetch_related("items_combo__producto")
        .order_by("nombre")
    )
    lista = []
    for p in qs:
        if p.es_combo:
            if p.combo_vencido:
                continue
            p.stock_actual = p.stock_disponible
        lista.append(p)
    return lista


def ajustar_componentes_combo(combo, unidades, tipo, observacion):
    """Mueve el stock de los componentes de un combo.

    unidades > 0: devuelve stock (anulacion / menos unidades vendidas).
    unidades < 0: descuenta stock (venta / mas unidades vendidas); valida stock y vencimiento.
    Registra un MovimientoStock por componente. Llamar dentro de transaction.atomic().
    """
    if unidades == 0:
        return
    items = list(combo.items_combo.select_related("producto"))
    if not items:
        raise ValueError(f"El combo '{combo.nombre}' no tiene componentes.")
    if unidades < 0 and combo.combo_vencido:
        raise ValueError(f"El combo '{combo.nombre}' está vencido.")
    for item in items:
        delta = item.cantidad * unidades
        comp = Producto.objects.select_for_update().get(pk=item.producto_id)
        if comp.stock_actual + delta < 0:
            raise ValueError(
                f"Stock insuficiente de '{comp.nombre}' para el combo '{combo.nombre}' "
                f"(necesita {-delta}, disponible {comp.stock_actual})."
            )
        Producto.objects.filter(pk=comp.pk).update(
            stock_actual=F("stock_actual") + delta,
            updated_at=timezone.now(),
        )
        MovimientoStock.objects.create(
            producto=comp,
            tipo=tipo,
            cantidad_delta=delta,
            observacion=f"{observacion} (combo {combo.nombre})"[:200],
        )


def vender_combo(venta, combo, cantidad):
    """Registra la venta de un combo: una sola linea de detalle apuntando al combo y
    descuento del stock de cada componente. Devuelve el subtotal. Dentro de transaction.atomic()."""
    if combo.combo_vencido:
        raise ValueError(f"El combo '{combo.nombre}' está vencido.")
    ajustar_componentes_combo(combo, -cantidad, "VENTA", f"Venta #{str(venta.id)[:8]}")
    precio = combo.precio_venta
    subtotal = precio * cantidad
    DetalleVenta.objects.create(
        venta=venta,
        producto=combo,
        cantidad=cantidad,
        precio_unitario=precio,
        subtotal=subtotal,
    )
    return subtotal
