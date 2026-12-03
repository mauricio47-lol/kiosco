import json
from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.db import transaction
from django.db.models import DecimalField, ExpressionWrapper, F, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .excel_caja import programar_actualizacion_por_venta
from .excel_catalogo import programar_actualizacion_catalogo
from .forms import ProductoForm
from .models import (
    Categoria,
    CierreCaja,
    DetalleVenta,
    MovimientoCaja,
    MovimientoStock,
    Producto,
    Venta,
)


def _parsear_fecha_cierre(fecha_str):
    if fecha_str:
        try:
            return date.fromisoformat(fecha_str)
        except ValueError:
            pass
    return timezone.localdate()


def _calcular_resumen_dia(fecha_obj):
    ventas_dia = Venta.objects.filter(fecha_hora__date=fecha_obj)
    cobradas = ventas_dia.filter(estado="COBRADA")
    anuladas_count = ventas_dia.filter(estado="ANULADA").count()

    totales = cobradas.aggregate(
        efectivo=Sum("total", filter=Q(metodo_pago="EFECTIVO")),
        transferencia=Sum("total", filter=Q(metodo_pago="TRANSFERENCIA")),
        debito=Sum("total", filter=Q(metodo_pago="DEBITO")),
        credito=Sum("total", filter=Q(metodo_pago="CREDITO")),
        general=Sum("total"),
    )

    total_efectivo = totales["efectivo"] or Decimal("0.00")
    total_transferencia = totales["transferencia"] or Decimal("0.00")
    total_debito = totales["debito"] or Decimal("0.00")
    total_credito = totales["credito"] or Decimal("0.00")
    total_vendido = totales["general"] or Decimal("0.00")
    total_digital = total_transferencia + total_debito + total_credito

    margen_expr = ExpressionWrapper(
        (F("precio_unitario") - F("producto__precio_costo")) * F("cantidad"),
        output_field=DecimalField(max_digits=12, decimal_places=2),
    )
    ganancia_res = DetalleVenta.objects.filter(
        venta__fecha_hora__date=fecha_obj,
        venta__estado="COBRADA",
    ).aggregate(ganancia=Sum(margen_expr))
    ganancia_estimada = ganancia_res["ganancia"] or Decimal("0.00")

    movimientos = MovimientoCaja.objects.filter(fecha_hora__date=fecha_obj).order_by("-fecha_hora")
    mov_totales = movimientos.aggregate(
        ingresos=Sum("monto", filter=Q(tipo="INGRESO")),
        egresos=Sum("monto", filter=Q(tipo="EGRESO")),
    )
    total_ingresos = mov_totales["ingresos"] or Decimal("0.00")
    total_egresos = mov_totales["egresos"] or Decimal("0.00")

    efectivo_esperado = total_efectivo + total_ingresos - total_egresos

    return {
        "cantidad_cobradas": cobradas.count(),
        "anuladas_count": anuladas_count,
        "total_efectivo": total_efectivo,
        "total_transferencia": total_transferencia,
        "total_debito": total_debito,
        "total_credito": total_credito,
        "total_digital": total_digital,
        "total_vendido": total_vendido,
        "ganancia_estimada": ganancia_estimada,
        "movimientos": movimientos,
        "total_ingresos": total_ingresos,
        "total_egresos": total_egresos,
        "efectivo_esperado": efectivo_esperado,
    }


def vista_inicio(request):
    hoy = timezone.localdate()
    resumen_hoy = _calcular_resumen_dia(hoy)

    productos_alerta_qs = Producto.objects.filter(
        activo=True,
        stock_actual__lte=F("stock_minimo"),
    ).order_by("stock_actual", "nombre")

    total_alertas_stock = productos_alerta_qs.count()
    sin_stock_count = productos_alerta_qs.filter(stock_actual=0).count()
    productos_alerta_preview = list(productos_alerta_qs[:4])

    cierre_hoy = (
        CierreCaja.objects.filter(fecha_cierre=hoy)
        .order_by("-fecha_hora_registro")
        .first()
    )

    top_productos_hoy = list(
        DetalleVenta.objects.filter(
            venta__fecha_hora__date=hoy,
            venta__estado="COBRADA",
        )
        .values("producto__nombre")
        .annotate(
            unidades=Sum("cantidad"),
            recaudado=Sum("subtotal"),
        )
        .order_by("-unidades", "-recaudado")[:5]
    )

    ultimas_ventas_hoy = list(
        Venta.objects.filter(fecha_hora__date=hoy).order_by("-fecha_hora")[:5]
    )

    contexto = {
        "hoy": hoy,
        "total_alertas_stock": total_alertas_stock,
        "sin_stock_count": sin_stock_count,
        "productos_alerta_preview": productos_alerta_preview,
        "cierre_hoy": cierre_hoy,
        "top_productos_hoy": top_productos_hoy,
        "ultimas_ventas_hoy": ultimas_ventas_hoy,
        **resumen_hoy,
    }
    return render(request, "kiosco/inicio.html", contexto)


def vista_caja(request):
    if request.method == "POST":
        carrito_raw = request.POST.get("carrito_json", "[]")
        metodo_pago = request.POST.get("metodo_pago", "EFECTIVO")

        metodos_validos = dict(Venta.METODOS_PAGO).keys()
        if metodo_pago not in metodos_validos:
            metodo_pago = "EFECTIVO"

        try:
            items = json.loads(carrito_raw)
        except json.JSONDecodeError:
            messages.error(request, "Error al leer los datos del carrito.")
            return redirect("kiosco:caja")

        if not items:
            messages.warning(request, "El ticket está vacío. Agregá al menos un producto.")
            return redirect("kiosco:caja")

        try:
            with transaction.atomic():
                venta = Venta.objects.create(
                    metodo_pago=metodo_pago,
                    estado="COBRADA",
                    total=Decimal("0.00"),
                )
                total_venta = Decimal("0.00")

                for item in items:
                    producto = Producto.objects.select_for_update().get(
                        pk=item["id"], activo=True
                    )
                    cantidad = int(item["cantidad"])

                    if cantidad <= 0:
                        raise ValueError(f"Cantidad inválida para {producto.nombre}.")
                    if producto.stock_actual < cantidad:
                        raise ValueError(
                            f"Stock insuficiente para '{producto.nombre}' (disponible: {producto.stock_actual})."
                        )

                    precio_unitario = producto.precio_venta
                    subtotal = precio_unitario * cantidad
                    total_venta += subtotal

                    DetalleVenta.objects.create(
                        venta=venta,
                        producto=producto,
                        cantidad=cantidad,
                        precio_unitario=precio_unitario,
                        subtotal=subtotal,
                    )

                    MovimientoStock.objects.create(
                        producto=producto,
                        tipo="VENTA",
                        cantidad_delta=-cantidad,
                        observacion=f"Venta #{str(venta.id)[:8]}",
                    )

                    Producto.objects.filter(pk=producto.pk).update(
                        stock_actual=F("stock_actual") - cantidad,
                        updated_at=timezone.now(),
                    )

                venta.total = total_venta
                venta.save(update_fields=["total"])

            messages.success(
                request,
                f"Venta cobrada por $ {total_venta:.2f} ({venta.get_metodo_pago_display()}).",
            )
            programar_actualizacion_catalogo()
            programar_actualizacion_por_venta(venta)
            return redirect(f"{reverse('kiosco:caja')}?venta_ok=1")

        except (Producto.DoesNotExist, ValueError, KeyError) as e:
            messages.error(request, f"No se pudo completar la venta: {e}")
            return redirect("kiosco:caja")

    productos = Producto.objects.filter(activo=True).select_related("categoria").order_by("nombre")
    catalogo_json = [
        {
            "id": str(p.id),
            "codigo": p.codigo_barras or "",
            "nombre": p.nombre,
            "categoria": p.categoria.nombre if p.categoria else "General",
            "precio": float(p.precio_venta),
            "stock": p.stock_actual,
        }
        for p in productos
    ]

    return render(
        request,
        "kiosco/caja.html",
        {
            "productos": productos,
            "catalogo_json": catalogo_json,
        },
    )


def vista_stock(request):
    form = ProductoForm()

    if request.method == "POST":
        form = ProductoForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                producto = form.save()
                if producto.stock_actual > 0:
                    MovimientoStock.objects.create(
                        producto=producto,
                        tipo="INGRESO",
                        cantidad_delta=producto.stock_actual,
                        observacion="Stock inicial al crear producto",
                    )
            programar_actualizacion_catalogo()
            messages.success(request, f"Producto '{producto.nombre}' agregado correctamente.")
            return redirect("kiosco:stock")

    query = request.GET.get("q", "").strip()
    solo_alerta = request.GET.get("alerta", "") == "1"

    # El filtrado (texto, categoria, stock bajo) se hace en vivo en el navegador (ver stock.html),
    # por eso se envian todos los productos activos y el buscador los ordena por relevancia.
    productos = Producto.objects.filter(activo=True).select_related("categoria")

    stock_bajo_count = Producto.objects.filter(
        activo=True, stock_actual__lte=F("stock_minimo")
    ).count()

    return render(
        request,
        "kiosco/stock.html",
        {
            "form": form,
            "productos": productos,
            "categorias": Categoria.objects.all(),
            "query": query,
            "solo_alerta": solo_alerta,
            "stock_bajo_count": stock_bajo_count,
        },
    )


@require_POST
def ajustar_stock(request, producto_id):
    producto = get_object_or_404(Producto, pk=producto_id, activo=True)
    accion = request.POST.get("accion")

    if accion == "sumar":
        delta = 1
    elif accion == "restar" and producto.stock_actual > 0:
        delta = -1
    else:
        return redirect("kiosco:stock")

    with transaction.atomic():
        Producto.objects.filter(pk=producto.pk).update(
            stock_actual=F("stock_actual") + delta,
            updated_at=timezone.now(),
        )
        MovimientoStock.objects.create(
            producto=producto,
            tipo="AJUSTE",
            cantidad_delta=delta,
            observacion="Ajuste rápido en pantalla de stock",
        )
        programar_actualizacion_catalogo()

    return redirect("kiosco:stock")


@require_POST
def editar_producto(request, producto_id):
    producto = get_object_or_404(Producto, pk=producto_id, activo=True)
    stock_anterior = producto.stock_actual
    form = ProductoForm(request.POST, instance=producto)

    if form.is_valid():
        with transaction.atomic():
            producto_actualizado = form.save()
            diferencia = producto_actualizado.stock_actual - stock_anterior
            if diferencia != 0:
                MovimientoStock.objects.create(
                    producto=producto_actualizado,
                    tipo="AJUSTE",
                    cantidad_delta=diferencia,
                    observacion="Ajuste manual al editar producto",
                )
        programar_actualizacion_catalogo()
        messages.success(request, f"Producto '{producto_actualizado.nombre}' actualizado.")
    else:
        for field, errors in form.errors.items():
            for error in errors:
                messages.error(request, f"No se pudo editar: {error}")

    return redirect("kiosco:stock")


@require_POST
def bajar_producto(request, producto_id):
    producto = get_object_or_404(Producto, pk=producto_id, activo=True)
    producto.activo = False
    producto.save(update_fields=["activo", "updated_at"])
    programar_actualizacion_catalogo()
    messages.info(request, f"Producto '{producto.nombre}' dado de baja del catálogo.")
    return redirect("kiosco:stock")


@require_POST
def crear_categoria(request):
    nombre = request.POST.get("nombre_categoria", "").strip()
    if not nombre:
        messages.error(request, "El nombre de la categoría no puede estar vacío.")
    elif Categoria.objects.filter(nombre__iexact=nombre).exists():
        messages.warning(request, f"La categoría '{nombre}' ya existe.")
    else:
        Categoria.objects.create(nombre=nombre)
        messages.success(request, f"Categoría '{nombre}' agregada.")
    return redirect("kiosco:stock")


def vista_ventas(request):
    query = request.GET.get("q", "").strip()
    metodo = request.GET.get("metodo", "").strip()
    fecha = request.GET.get("fecha", "").strip()

    ventas_qs = Venta.objects.all().order_by("-fecha_hora")

    if metodo:
        ventas_qs = ventas_qs.filter(metodo_pago=metodo)
    if fecha:
        ventas_qs = ventas_qs.filter(fecha_hora__date=fecha)
    if query:
        ventas_por_producto = DetalleVenta.objects.filter(
            producto__nombre__icontains=query
        ).values_list("venta_id", flat=True)
        ventas_qs = ventas_qs.filter(
            Q(id__icontains=query) | Q(pk__in=ventas_por_producto)
        )

    resumen = ventas_qs.filter(estado="COBRADA").aggregate(
        total_recaudado=Sum("total")
    )
    total_recaudado = resumen["total_recaudado"] or Decimal("0.00")
    cantidad_cobradas = ventas_qs.filter(estado="COBRADA").count()

    ventas = list(ventas_qs[:100])

    detalles = DetalleVenta.objects.filter(venta__in=ventas).select_related("producto")
    detalles_por_venta = {}
    for d in detalles:
        detalles_por_venta.setdefault(d.venta_id, []).append(
            {
                "nombre": d.producto.nombre,
                "cantidad": d.cantidad,
                "precio_unitario": float(d.precio_unitario),
                "subtotal": float(d.subtotal),
            }
        )

    for v in ventas:
        v.items_detalle = detalles_por_venta.get(v.id, [])
        v.items_json = json.dumps(v.items_detalle)

    return render(
        request,
        "kiosco/ventas.html",
        {
            "ventas": ventas,
            "query": query,
            "metodo": metodo,
            "fecha": fecha,
            "metodos_pago": Venta.METODOS_PAGO,
            "total_recaudado": total_recaudado,
            "cantidad_cobradas": cantidad_cobradas,
        },
    )


@require_POST
def anular_venta(request, venta_id):
    venta = get_object_or_404(Venta, pk=venta_id)

    if venta.estado == "ANULADA":
        messages.warning(request, "Esta venta ya se encontraba anulada.")
        return redirect("kiosco:ventas")

    with transaction.atomic():
        detalles = DetalleVenta.objects.filter(venta=venta).select_related("producto")
        for detalle in detalles:
            Producto.objects.filter(pk=detalle.producto_id).update(
                stock_actual=F("stock_actual") + detalle.cantidad,
                updated_at=timezone.now(),
            )
            MovimientoStock.objects.create(
                producto=detalle.producto,
                tipo="INGRESO",
                cantidad_delta=detalle.cantidad,
                observacion=f"Devolución por anulación Venta #{str(venta.id)[:8]}",
            )

        venta.estado = "ANULADA"
        venta.sincronizado = False
        venta.save(update_fields=["estado", "sincronizado"])

    messages.info(request, f"Venta #{str(venta.id)[:8]} anulada y stock restaurado.")
    return redirect("kiosco:ventas")


def vista_cierre(request):
    fecha_obj = _parsear_fecha_cierre(request.GET.get("fecha", "").strip())
    resumen = _calcular_resumen_dia(fecha_obj)
    ultimos_cierres = CierreCaja.objects.order_by("-fecha_hora_registro")[:10]

    contexto = {
        "fecha_seleccionada": fecha_obj.isoformat(),
        "fecha_display": fecha_obj.strftime("%d/%m/%Y"),
        "ultimos_cierres": ultimos_cierres,
        **resumen,
    }
    return render(request, "kiosco/cierre.html", contexto)


@require_POST
def registrar_movimiento_caja(request):
    fecha_str = request.POST.get("fecha_cierre", "")
    fecha_obj = _parsear_fecha_cierre(fecha_str)
    tipo = request.POST.get("tipo", "EGRESO")
    concepto = request.POST.get("concepto", "").strip()
    monto_raw = request.POST.get("monto", "0").strip()

    if tipo not in ("INGRESO", "EGRESO"):
        tipo = "EGRESO"

    try:
        monto = Decimal(monto_raw)
    except InvalidOperation:
        monto = Decimal("0.00")

    if not concepto or monto <= 0:
        messages.error(request, "Completá un concepto y un monto mayor a 0.")
        return redirect(f"{reverse('kiosco:cierre')}?fecha={fecha_obj.isoformat()}")

    ahora = timezone.localtime()
    fecha_registro = ahora.replace(
        year=fecha_obj.year, month=fecha_obj.month, day=fecha_obj.day
    )

    MovimientoCaja.objects.create(
        fecha_hora=fecha_registro,
        tipo=tipo,
        concepto=concepto,
        monto=monto,
    )
    messages.success(request, f"Movimiento registrado: {concepto} ($ {monto:.2f}).")
    return redirect(f"{reverse('kiosco:cierre')}?fecha={fecha_obj.isoformat()}")


@require_POST
def eliminar_movimiento_caja(request, mov_id):
    mov = get_object_or_404(MovimientoCaja, pk=mov_id)
    fecha_iso = timezone.localtime(mov.fecha_hora).date().isoformat()
    mov.delete()
    messages.info(request, "Movimiento de caja eliminado.")
    return redirect(f"{reverse('kiosco:cierre')}?fecha={fecha_iso}")


@require_POST
def guardar_cierre_caja(request):
    fecha_obj = _parsear_fecha_cierre(request.POST.get("fecha_cierre", ""))
    observaciones = request.POST.get("observaciones", "").strip()

    try:
        efectivo_real = Decimal(request.POST.get("efectivo_real", "0").strip())
    except InvalidOperation:
        messages.error(request, "Ingresá un monto válido para el efectivo contado.")
        return redirect(f"{reverse('kiosco:cierre')}?fecha={fecha_obj.isoformat()}")

    if efectivo_real < 0:
        messages.error(request, "El efectivo contado no puede ser negativo.")
        return redirect(f"{reverse('kiosco:cierre')}?fecha={fecha_obj.isoformat()}")

    resumen = _calcular_resumen_dia(fecha_obj)
    diferencia = efectivo_real - resumen["efectivo_esperado"]

    CierreCaja.objects.create(
        fecha_cierre=fecha_obj,
        total_efectivo_sistema=resumen["total_efectivo"],
        total_transferencia=resumen["total_transferencia"],
        total_debito=resumen["total_debito"],
        total_credito=resumen["total_credito"],
        total_ingresos_caja=resumen["total_ingresos"],
        total_egresos_caja=resumen["total_egresos"],
        efectivo_esperado=resumen["efectivo_esperado"],
        efectivo_real=efectivo_real,
        diferencia=diferencia,
        observaciones=observaciones,
    )

    messages.success(request, f"Cierre del {fecha_obj.strftime('%d/%m/%Y')} guardado correctamente.")
    return redirect(f"{reverse('kiosco:cierre')}?fecha={fecha_obj.isoformat()}")