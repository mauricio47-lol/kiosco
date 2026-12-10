from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db.models import Count, Sum
from django.shortcuts import render
from django.utils import timezone

from .models import DetalleVenta, Venta

CERO = Decimal("0")
DECIMO = Decimal("0.1")


def _parsear_fecha(texto):
    try:
        return datetime.strptime((texto or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _inicio_de_dia(dia):
    """Medianoche local (aware) de una fecha."""
    return timezone.make_aware(datetime.combine(dia, time.min))


def _resolver_rango(request):
    """(periodo_activo, desde, hasta) con fechas locales; hasta es inclusivo."""
    hoy = timezone.localdate()
    desde = _parsear_fecha(request.GET.get("desde"))
    hasta = _parsear_fecha(request.GET.get("hasta"))
    if desde or hasta:
        if desde and hasta and desde > hasta:
            desde, hasta = hasta, desde
        return "personalizado", desde, hasta

    periodo = request.GET.get("periodo", "mes")
    if periodo == "hoy":
        return "hoy", hoy, hoy
    if periodo == "semana":
        return "semana", hoy - timedelta(days=hoy.weekday()), hoy
    return "mes", hoy.replace(day=1), hoy


def _pct(parte, total):
    if not total:
        return Decimal("0.0")
    return (Decimal(parte) * 100 / Decimal(total)).quantize(DECIMO)


def _texto_periodo(desde, hasta):
    """Texto legible del período filtrado para el modal de productos por categoría."""
    if desde and hasta:
        if desde == hasta:
            return f"{desde:%d/%m/%Y}"
        return f"{desde:%d/%m/%Y} al {hasta:%d/%m/%Y}"
    if desde:
        return f"Desde el {desde:%d/%m/%Y}"
    if hasta:
        return f"Hasta el {hasta:%d/%m/%Y}"
    return "Todo el período"


def _costo_unitario(producto):
    costo = producto.costo_calculado
    if callable(costo):
        costo = costo()
    return Decimal(str(costo or 0))


def vista_reportes(request):
    periodo, desde, hasta = _resolver_rango(request)

    ventas = Venta.objects.filter(estado="COBRADA")
    if desde:
        ventas = ventas.filter(fecha_hora__gte=_inicio_de_dia(desde))
    if hasta:
        ventas = ventas.filter(fecha_hora__lt=_inicio_de_dia(hasta + timedelta(days=1)))

    # --- KPIs de ventas ---
    agregado = ventas.aggregate(total=Sum("total"), n=Count("pk"))
    total_vendido = agregado["total"] or CERO
    cantidad_ventas = agregado["n"] or 0

    # --- Detalle: costo por línea, categorías y productos ---
    detalles = DetalleVenta.objects.filter(venta__in=ventas).select_related(
        "producto", "producto__categoria", "venta"
    )

    costo_reposicion = CERO
    por_categoria = {}
    por_producto = {}
    por_cat_prod = {}  # clave de categoría -> {pk del producto: acumulados}
    for d in detalles:
        producto = d.producto
        costo_linea = _costo_unitario(producto) * d.cantidad
        vendido_linea = d.subtotal or CERO
        ganancia_linea = vendido_linea - costo_linea
        costo_reposicion += costo_linea

        categoria = producto.categoria.nombre if producto.categoria_id else "Sin categoría"
        clave_cat = categoria if producto.categoria_id else "sin_categoria"

        cat = por_categoria.setdefault(
            categoria, {"nombre": categoria, "unidades": 0, "vendido": CERO, "costo": CERO}
        )
        cat["unidades"] += d.cantidad
        cat["vendido"] += vendido_linea
        cat["costo"] += costo_linea
        cat["clave"] = clave_cat

        fila_prod = por_cat_prod.setdefault(clave_cat, {}).setdefault(
            producto.pk,
            {
                "producto": producto,
                "nombre": producto.nombre,
                "es_combo": bool(producto.es_combo),
                "unidades": 0,
                "vendido": CERO,
                "costo": CERO,
            },
        )
        fila_prod["unidades"] += d.cantidad
        fila_prod["vendido"] += vendido_linea
        fila_prod["costo"] += costo_linea

        prod = por_producto.setdefault(
            producto.pk,
            {"nombre": producto.nombre, "categoria": categoria, "unidades": 0, "vendido": CERO, "ganancia": CERO},
        )
        prod["unidades"] += d.cantidad
        prod["vendido"] += vendido_linea
        prod["ganancia"] += ganancia_linea

    # --- Productos exactos vendidos por categoría (para el modal "Ver productos") ---
    productos_por_categoria = {}
    for clave_cat, filas in por_cat_prod.items():
        lista = [
            {
                "nombre": f["nombre"],
                "es_combo": f["es_combo"],
                "unidades": f["unidades"],
                "vendido": round(float(f["vendido"]), 2),
                "costo": round(float(f["costo"]), 2),
                "ganancia": round(float(f["vendido"] - f["costo"]), 2),
                "stock_actual": f["producto"].stock_disponible,
            }
            for f in filas.values()
        ]
        lista.sort(key=lambda p: (p["unidades"], p["vendido"]), reverse=True)
        productos_por_categoria[clave_cat] = lista

    ganancia_bruta = total_vendido - costo_reposicion
    margen_pct = _pct(ganancia_bruta, total_vendido)
    ticket_promedio = (total_vendido / cantidad_ventas) if cantidad_ventas else CERO

    # --- Por categoría (ordenado por vendido desc) + totales ---
    categorias = sorted(por_categoria.values(), key=lambda c: c["vendido"], reverse=True)
    totales_cat = {"unidades": 0, "vendido": CERO, "costo": CERO}
    for c in categorias:
        c["ganancia"] = c["vendido"] - c["costo"]
        c["margen_pct"] = _pct(c["ganancia"], c["vendido"])
        totales_cat["unidades"] += c["unidades"]
        totales_cat["vendido"] += c["vendido"]
        totales_cat["costo"] += c["costo"]
    totales_cat["ganancia"] = totales_cat["vendido"] - totales_cat["costo"]
    totales_cat["margen_pct"] = _pct(totales_cat["ganancia"], totales_cat["vendido"])

    # --- Top 15 productos por unidades ---
    top_productos = sorted(
        por_producto.values(), key=lambda p: (p["unidades"], p["vendido"]), reverse=True
    )[:15]

    # --- Franjas horarias (00 a 23) por hora local ---
    franjas = [{"hora": h, "etiqueta": f"{h:02d}:00", "tickets": 0, "monto": CERO} for h in range(24)]
    for fecha_hora, total in ventas.values_list("fecha_hora", "total"):
        if timezone.is_aware(fecha_hora):
            fecha_hora = timezone.localtime(fecha_hora)
        franja = franjas[fecha_hora.hour]
        franja["tickets"] += 1
        franja["monto"] += total or CERO

    pico = max(franjas, key=lambda f: f["monto"])
    monto_pico = pico["monto"]
    for f in franjas:
        f["es_pico"] = bool(monto_pico > 0 and f is pico)
        f["pct_barra"] = int(f["monto"] * 100 / monto_pico) if monto_pico > 0 else 0

    contexto = {
        "periodo_activo": periodo,
        "desde": desde.isoformat() if desde else "",
        "hasta": hasta.isoformat() if hasta else "",
        "total_vendido": total_vendido,
        "cantidad_ventas": cantidad_ventas,
        "costo_reposicion": costo_reposicion,
        "ganancia_bruta": ganancia_bruta,
        "margen_pct": margen_pct,
        "ticket_promedio": ticket_promedio,
        "categorias": categorias,
        "totales_cat": totales_cat,
        "top_productos": top_productos,
        "franjas": franjas,
        "productos_por_categoria": productos_por_categoria,
        "periodo_texto": _texto_periodo(desde, hasta),
    }
    return render(request, "kiosco/reportes.html", contexto)
