"""Utilidades de combos / promociones.

Un combo es un Producto con es_combo=True: no tiene stock propio, se arma con renglones
(ComboItem). Cada renglón pide `cantidad` unidades a elegir entre sus `productos_opciones`
(una sola opción = componente fijo; varias = sabores combinables). Al venderse se descuenta
el stock exacto de los productos elegidos y se guarda en `opciones_combo_json`.
"""
import uuid

from django.db.models import F
from django.utils import timezone

from .models import DetalleVenta, MovimientoStock, Producto

_PREFETCH = ("items_combo__producto", "items_combo__productos_opciones")


def _anotar(p):
    """Agrega a la instancia (solo en memoria) los datos que usa la pantalla de Productos."""
    if p.es_combo:
        p.stock_vis = p.stock_disponible
        p.detalle_combo = " + ".join(i.resumen for i in p.items_combo.all())
    else:
        p.stock_vis = p.stock_actual
        p.detalle_combo = ""
    p.es_sin = p.stock_vis <= 0
    p.es_bajo = (not p.es_sin) and p.stock_vis <= p.stock_minimo
    return p


def productos_activos_con_estado():
    """Productos y combos activos, con stock visible y estado (sin stock / bajo / ok).
    Para los combos el estado considera stock_disponible y combo_vencido."""
    qs = Producto.objects.filter(activo=True).select_related("categoria").prefetch_related(*_PREFETCH)
    return [_anotar(p) for p in qs]


def resumen_stock():
    simples = Producto.objects.filter(activo=True, es_combo=False)
    total = simples.count()
    bajo = simples.filter(stock_actual__gt=0, stock_actual__lte=F("stock_minimo")).count()
    sin_stock = simples.filter(stock_actual__lte=0).count()
    combos = Producto.objects.filter(activo=True, es_combo=True).prefetch_related(*_PREFETCH)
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
        .prefetch_related(*_PREFETCH)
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


def items_combo_json(combo):
    """Renglones del combo para el navegador: cantidad, etiqueta y opciones activas con su stock."""
    if not combo.es_combo:
        return []
    filas = []
    for it in combo.items_combo.all():
        opciones = sorted(it.opciones_lista(solo_activas=True), key=lambda o: o.nombre.lower())
        filas.append({
            "item": str(it.pk),
            "cantidad": it.cantidad,
            "etiqueta_grupo": it.etiqueta_grupo or "",
            "opciones": [
                {"id": str(o.id), "nombre": o.nombre, "stock_actual": o.stock_actual} for o in opciones
            ],
        })
    return filas


# ------------------------------------------------------------------ consumo exacto
def _uuid_texto(valor):
    try:
        return str(uuid.UUID(str(valor)))
    except (ValueError, AttributeError, TypeError):
        return None


def texto_variante(consumo):
    """'1x Smirnoff Watermelon, 1x Smirnoff Green Apple' (solo lo que se eligió entre sabores)."""
    return ", ".join(f"{f['cantidad']}x {f['nombre']}" for f in consumo if f.get("elegido"))[:250]


def resolver_consumo(combo, cantidad, elegidas=None, solo_activas=True):
    """Productos exactos que consume vender `cantidad` combos.

    elegidas: [{"item": <id renglón>, "id": <id producto>, "cantidad": n}] con el TOTAL por sabor
    (para todos los combos de la línea). Los renglones con una sola opción se completan solos.
    Devuelve [{"producto_id", "nombre", "cantidad", "elegido"}].
    """
    if cantidad <= 0:
        raise ValueError("La cantidad tiene que ser mayor a 0.")
    items = list(combo.items_combo.all())
    if not items:
        raise ValueError(f"El combo '{combo.nombre}' no tiene componentes.")

    por_item = {}
    for e in elegidas or []:
        if not isinstance(e, dict):
            raise ValueError("La elección de sabores es inválida.")
        item_id, prod_id = _uuid_texto(e.get("item")), _uuid_texto(e.get("id"))
        try:
            n = int(e.get("cantidad"))
        except (TypeError, ValueError):
            raise ValueError("La elección de sabores es inválida.")
        if item_id is None or prod_id is None or n < 0:
            raise ValueError("La elección de sabores es inválida.")
        if n:
            fila = por_item.setdefault(item_id, {})
            fila[prod_id] = fila.get(prod_id, 0) + n

    consumo = {}
    for item in items:
        opciones = item.opciones_lista(solo_activas=solo_activas)
        requerido = item.cantidad * cantidad
        if not opciones:
            raise ValueError(f"'{item.etiqueta_visible}' del combo '{combo.nombre}' no tiene productos disponibles.")
        if len(opciones) == 1:
            reparto, elegible = {str(opciones[0].pk): requerido}, False
        else:
            reparto, elegible = por_item.get(str(item.pk), {}), True
            validos = {str(o.pk) for o in opciones}
            if any(pid not in validos for pid in reparto):
                raise ValueError(f"Elegiste un producto que no es parte de '{item.etiqueta_visible}'.")
            if sum(reparto.values()) != requerido:
                raise ValueError(
                    f"Elegí exactamente {requerido} unidad(es) de '{item.etiqueta_visible}' "
                    f"para el combo '{combo.nombre}'."
                )
        nombres = {str(o.pk): o.nombre for o in opciones}
        for pid, n in reparto.items():
            fila = consumo.setdefault(
                pid, {"producto_id": pid, "nombre": nombres[pid], "cantidad": 0, "elegido": False}
            )
            fila["cantidad"] += n
            fila["elegido"] = fila["elegido"] or elegible
    return list(consumo.values())


def descontar_consumo(consumo, tipo, observacion):
    """Descuenta cada producto del consumo (valida stock) y registra su MovimientoStock.
    Llamar dentro de transaction.atomic()."""
    for fila in sorted(consumo, key=lambda f: f["producto_id"]):
        n = int(fila["cantidad"])
        p = Producto.objects.select_for_update().get(pk=fila["producto_id"])
        if p.stock_actual < n:
            raise ValueError(
                f"Stock insuficiente de '{p.nombre}' (necesita {n}, disponible {p.stock_actual})."
            )
        Producto.objects.filter(pk=p.pk).update(
            stock_actual=F("stock_actual") - n, updated_at=timezone.now()
        )
        MovimientoStock.objects.create(
            producto=p, tipo=tipo, cantidad_delta=-n, observacion=observacion[:200]
        )


def devolver_consumo(consumo, tipo, observacion):
    """Devuelve el stock exactamente a los producto_id del consumo."""
    for fila in sorted(consumo, key=lambda f: f["producto_id"]):
        n = int(fila["cantidad"])
        p = Producto.objects.select_for_update().get(pk=fila["producto_id"])
        Producto.objects.filter(pk=p.pk).update(
            stock_actual=F("stock_actual") + n, updated_at=timezone.now()
        )
        MovimientoStock.objects.create(
            producto=p, tipo=tipo, cantidad_delta=n, observacion=observacion[:200]
        )


def consumo_de_detalle(det):
    """Consumo guardado en el detalle; en ventas viejas (sin JSON) se deduce de los renglones."""
    guardado = det.opciones_combo_json or []
    if guardado:
        return [dict(f) for f in guardado]
    return resolver_consumo(det.producto, det.cantidad, None, solo_activas=False)


def parte_proporcional(consumo, total, parte):
    """Consumo correspondiente a `parte` de `total` combos. Si los sabores elegidos no se pueden
    repartir en partes enteras, solo se admite la línea completa."""
    if total <= 0 or parte < 0:
        raise ValueError("Cantidad inválida.")
    if parte == total:
        return [dict(f) for f in consumo]
    resultado = []
    for f in consumo:
        n, resto = divmod(int(f["cantidad"]) * parte, total)
        if resto:
            raise ValueError(
                "Este combo tiene sabores elegidos que no se pueden dividir por unidad: "
                "quitá/anulá la línea completa y volvé a cargarla."
            )
        if n > 0:
            nueva = dict(f)
            nueva["cantidad"] = n
            resultado.append(nueva)
    return resultado


def sumar_consumos(listas):
    acumulado = {}
    for lista in listas:
        for f in lista:
            clave = f["producto_id"]
            if clave in acumulado:
                acumulado[clave]["cantidad"] += int(f["cantidad"])
                acumulado[clave]["elegido"] = acumulado[clave].get("elegido", False) or f.get("elegido", False)
            else:
                fila = dict(f)
                fila["cantidad"] = int(f["cantidad"])
                acumulado[clave] = fila
    return list(acumulado.values())


def devolver_parte_detalle(det, unidades, tipo, observacion):
    """Devuelve el stock de `unidades` combos de un detalle (venta o mesa) a los productos exactos.
    Retorna (json_restante, variante_restante) para el detalle que sigue existiendo."""
    consumo = consumo_de_detalle(det)
    parte = parte_proporcional(consumo, det.cantidad, unidades)
    restante = parte_proporcional(consumo, det.cantidad, det.cantidad - unidades)
    devolver_consumo(parte, tipo, f"{observacion} (combo {det.producto.nombre})")
    return restante, texto_variante(restante)


def ajustar_detalle_combo(det, nueva, observacion):
    """Cambia la cantidad de un combo ya vendido moviendo stock de los productos guardados.
    Actualiza en memoria opciones_combo_json / detalle_variante (el llamador guarda)."""
    consumo = consumo_de_detalle(det)
    delta = nueva - det.cantidad
    if delta < 0:
        parte = parte_proporcional(consumo, det.cantidad, -delta)
        devolver_consumo(parte, "AJUSTE", f"{observacion} (combo {det.producto.nombre})")
    elif delta > 0:
        if det.producto.combo_vencido:
            raise ValueError(f"El combo '{det.producto.nombre}' está vencido.")
        parte = parte_proporcional(consumo, det.cantidad, delta)
        descontar_consumo(parte, "AJUSTE", f"{observacion} (combo {det.producto.nombre})")
    nuevo = parte_proporcional(consumo, det.cantidad, nueva) if nueva > 0 else []
    det.opciones_combo_json = nuevo
    det.detalle_variante = texto_variante(nuevo)


def ajustar_componentes_combo(combo, unidades, tipo, observacion):
    """Compatibilidad: mueve el stock de combos sin sabores a elegir.
    unidades > 0 devuelve; unidades < 0 descuenta (valida stock y vencimiento)."""
    if unidades == 0:
        return
    if unidades < 0 and combo.combo_vencido:
        raise ValueError(f"El combo '{combo.nombre}' está vencido.")
    consumo = resolver_consumo(combo, abs(unidades), None, solo_activas=unidades < 0)
    obs = f"{observacion} (combo {combo.nombre})"
    if unidades < 0:
        descontar_consumo(consumo, tipo, obs)
    else:
        devolver_consumo(consumo, tipo, obs)


def vender_combo(venta, combo, cantidad, elegidas=None):
    """Registra la venta de un combo: una sola linea de detalle apuntando al combo, con los
    productos exactos consumidos, y descuento de su stock. Devuelve el subtotal.
    Dentro de transaction.atomic()."""
    if combo.combo_vencido:
        raise ValueError(f"El combo '{combo.nombre}' está vencido.")
    consumo = resolver_consumo(combo, cantidad, elegidas)
    descontar_consumo(consumo, "VENTA", f"Venta #{str(venta.id)[:8]} (combo {combo.nombre})")
    precio = combo.precio_venta
    subtotal = precio * cantidad
    DetalleVenta.objects.create(
        venta=venta,
        producto=combo,
        cantidad=cantidad,
        precio_unitario=precio,
        subtotal=subtotal,
        opciones_combo_json=consumo,
        detalle_variante=texto_variante(consumo),
    )
    return subtotal
