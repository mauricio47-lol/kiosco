import json
import uuid
from datetime import date
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation

from django.contrib import messages
from django.db import transaction
from django.db.models import Count, DecimalField, ExpressionWrapper, F, Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from .excel_caja import programar_actualizacion_por_venta
from .excel_catalogo import programar_actualizacion_catalogo
from .combos_utils import (
    productos_activos_con_estado,
    items_combo_json,
    productos_para_caja,
    resumen_stock,
    vender_combo,
)
from .forms import ProductoForm
from .models_turnos import Turno
from .pago_mixto import parsear_montos_mixto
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
        efectivo=Sum("monto_efectivo"),
        digital=Sum("monto_transferencia"),
        debito=Sum("total", filter=Q(metodo_pago="DEBITO")),
        credito=Sum("total", filter=Q(metodo_pago="CREDITO")),
        general=Sum("total"),
    )

    total_efectivo = totales["efectivo"] or Decimal("0.00")
    total_digital = totales["digital"] or Decimal("0.00")
    total_debito = totales["debito"] or Decimal("0.00")
    total_credito = totales["credito"] or Decimal("0.00")
    total_vendido = totales["general"] or Decimal("0.00")
    # Transferencia = lo digital que no es debito/credito (incluye la parte transferida de los pagos mixtos)
    total_transferencia = total_digital - total_debito - total_credito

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
        es_combo=False,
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
    turno_abierto = Turno.objects.filter(estado="ABIERTO").first()

    if request.method == "POST":
        if turno_abierto is None:
            messages.error(
                request,
                "No hay ningún turno abierto. Abrí un turno antes de registrar ventas.",
            )
            return redirect("kiosco:caja")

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
                    turno=turno_abierto,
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
                    if producto.es_combo:
                        # Una sola linea de detalle (el combo) y descuento de cada componente
                        total_venta += vender_combo(venta, producto, cantidad, item.get("opciones"))
                        continue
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
                if metodo_pago == "MIXTO":
                    # Ambos montos > 0 y efectivo + transferencia == total (tolerancia $ 0,01)
                    venta.monto_efectivo, venta.monto_transferencia = parsear_montos_mixto(
                        request.POST.get("monto_efectivo"),
                        request.POST.get("monto_transferencia"),
                        total_venta,
                    )
                venta.save(update_fields=["total", "monto_efectivo", "monto_transferencia"])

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

    # Incluye combos vigentes (con stock_disponible como stock); excluye los vencidos
    productos = productos_para_caja()
    catalogo_json = [
        {
            "id": str(p.id),
            "codigo": p.codigo_barras or "",
            "nombre": p.nombre,
            "categoria": p.categoria.nombre if p.categoria else "General",
            "precio": float(p.precio_venta),
            "stock": p.stock_actual,
            "combo": p.es_combo,
            "items_combo": items_combo_json(p),
        }
        for p in productos
    ]

    ahora = timezone.localtime()
    if ahora.hour < 13:
        turno_sugerido = "MANANA"
    elif ahora.hour < 20:
        turno_sugerido = "TARDE"
    else:
        turno_sugerido = "NOCHE"
    ultimo_turno = Turno.objects.filter(estado="CERRADO").order_by("-cerrado_en").first()

    return render(
        request,
        "kiosco/caja.html",
        {
            "productos": productos,
            "catalogo_json": catalogo_json,
            "turno_abierto": turno_abierto,
            "nombres_turno": Turno.NOMBRES,
            "turno_sugerido": turno_sugerido,
            "cambio_anterior": ultimo_turno.efectivo_en_caja_cierre if ultimo_turno else Decimal("0.00"),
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
    categoria_sel = request.GET.get("categoria", "").strip()

    # El filtrado (texto, categoria, stock bajo) se hace en vivo en el navegador (ver stock.html),
    # por eso se envian todos los productos activos y el buscador los ordena por relevancia.
    productos = productos_activos_con_estado()
    tipo_sel = request.GET.get("tipo", "").strip()
    if tipo_sel not in ("simples", "combos"):
        tipo_sel = ""

    stock_bajo_count = sum(1 for p in productos if p.es_bajo)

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
            "categoria_sel": categoria_sel,
            "tipo_sel": tipo_sel,
            "resumen": _resumen_stock(),
        },
    )


def _es_ajax(request):
    return (
        request.headers.get('x-requested-with') == 'XMLHttpRequest'
        or 'application/json' in request.headers.get('accept', '')
    )


def _next_seguro(request, default='kiosco:stock'):
    """URL 'next' (POST o GET) solo si es interna; si no, la pantalla por defecto."""
    destino = request.POST.get('next') or request.GET.get('next') or ''
    if destino and url_has_allowed_host_and_scheme(
        destino, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return destino
    return reverse(default)


def _resumen_stock():
    # Incluye combos (estado segun stock_disponible y vencimiento)
    return resumen_stock()


def _estado_stock(stock, minimo):
    if stock <= 0:
        return 'Sin stock', 'danger'
    if stock <= minimo:
        return 'Stock bajo', 'warning'
    return 'OK', 'success'


def _entero_estricto(valor):
    try:
        d = Decimal(str(valor).strip().replace(',', '.'))
    except (InvalidOperation, ValueError):
        raise ValueError('Ingresá un número entero válido.')
    if not d.is_finite() or d != d.to_integral_value():
        raise ValueError('Ingresá un número entero válido.')
    return int(d)


@require_POST
def ajustar_stock(request, producto_id):
    """Ajuste de stock: sumar/restar 1, fijar stock contado o sumar/restar una cantidad.
    Si la petición es AJAX responde JSON; si es un formulario normal redirige."""
    ajax = _es_ajax(request)
    accion = request.POST.get('accion', '')
    motivo = request.POST.get('motivo', '').strip()[:100]

    try:
        with transaction.atomic():
            producto = get_object_or_404(
                Producto.objects.select_for_update(), pk=producto_id, activo=True
            )
            stock = producto.stock_actual

            if accion == 'sumar':
                delta = 1
                observacion = 'Ajuste rápido en pantalla de stock'
            elif accion == 'restar':
                if stock <= 0:
                    raise ValueError('No hay stock para descontar.')
                delta = -1
                observacion = 'Ajuste rápido en pantalla de stock'
            elif accion == 'fijar':
                nuevo = _entero_estricto(request.POST.get('valor', ''))
                if nuevo < 0:
                    raise ValueError('El stock contado no puede ser negativo.')
                delta = nuevo - stock
                observacion = f'Stock real contado (de {stock} a {nuevo})'
            elif accion == 'delta':
                delta = _entero_estricto(request.POST.get('valor', ''))
                if stock + delta < 0:
                    raise ValueError(f'El ajuste dejaría el stock en negativo (hay {stock} u.).')
                observacion = 'Ajuste manual'
            else:
                raise ValueError('Acción de ajuste inválida.')

            if motivo:
                observacion = f'{observacion}: {motivo}'

            if delta != 0:
                producto.stock_actual = stock + delta
                producto.save(update_fields=['stock_actual', 'updated_at'])
                MovimientoStock.objects.create(
                    producto=producto,
                    tipo='AJUSTE',
                    cantidad_delta=delta,
                    observacion=observacion[:200],
                )
    except ValueError as e:
        if ajax:
            return JsonResponse({'ok': False, 'error': str(e)}, status=400)
        messages.error(request, str(e))
        return redirect(_next_seguro(request))

    if delta != 0:
        programar_actualizacion_catalogo()

    if ajax:
        estado_label, estado_clase = _estado_stock(producto.stock_actual, producto.stock_minimo)
        return JsonResponse({
            'ok': True,
            'producto_id': str(producto.pk),
            'stock_actual': producto.stock_actual,
            'delta': delta,
            'estado_label': estado_label,
            'estado_clase': estado_clase,
            'resumen': _resumen_stock(),
        })
    return redirect(_next_seguro(request))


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

    return redirect(_next_seguro(request))


# ------------------------------------------------------------------ reposición de stock
def _entero_en_rango(valor, etiqueta, minimo, maximo):
    try:
        n = _entero_estricto(valor)
    except ValueError:
        raise ValueError(f'{etiqueta}: ingresá un número entero válido.')
    if n < minimo or n > maximo:
        raise ValueError(f'{etiqueta} debe estar entre {minimo} y {maximo}.')
    return n


def _importe_positivo(valor, etiqueta):
    try:
        d = Decimal(str(valor).strip().replace(',', '.'))
    except (InvalidOperation, ValueError):
        raise ValueError(f'{etiqueta}: ingresá un importe válido.')
    if not d.is_finite() or d <= 0 or d >= Decimal('100000000'):
        raise ValueError(f'{etiqueta} debe ser mayor a 0 y menor a 100.000.000.')
    return d


def _plural(n, singular, plural):
    return singular if n == 1 else plural


def _procesar_linea_reposicion(linea, observacion):
    """Aplica una línea del ticket de compra. Devuelve 'nuevo' o 'repuesto'.
    Debe llamarse dentro de transaction.atomic()."""
    cant = _entero_en_rango(linea.get('cant'), 'Cant. ticket', 1, 100000)
    bulto = _entero_en_rango(linea.get('bulto') or 1, 'Unid. x bulto', 1, 100000)
    total = _importe_positivo(linea.get('total'), 'Total pagado')
    entran = cant * bulto
    if entran > 1000000:
        raise ValueError('entran demasiadas unidades en una sola línea (máximo 1.000.000).')
    costo = (total / entran).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    detalle = f'Reposición: {cant} x {bulto} u. por $ {total:.2f}'
    if observacion:
        detalle = f'{detalle} - {observacion}'
    detalle = detalle[:200]

    if linea.get('nuevo'):
        nombre = str(linea.get('nombre') or '').strip()[:150]
        if not nombre:
            raise ValueError('falta el nombre del producto nuevo.')
        codigo = str(linea.get('codigo') or '').strip()[:50] or None
        if codigo:
            # codigo_barras es único en toda la tabla (también entre productos dados de baja)
            existente = Producto.objects.filter(codigo_barras=codigo).first()
            if existente:
                baja = '' if existente.activo else ' (dado de baja)'
                raise ValueError(f'el código de barras {codigo} ya pertenece a {existente.nombre}{baja}.')
        venta = _importe_positivo(linea.get('precio_venta'), 'Precio de venta')
        categoria = None
        cat_id = str(linea.get('categoria') or '').strip()
        if cat_id:
            try:
                categoria = Categoria.objects.filter(pk=uuid.UUID(cat_id)).first()
            except ValueError:
                categoria = None
        minimo_raw = linea.get('stock_minimo')
        minimo = _entero_en_rango(3 if minimo_raw in (None, '') else minimo_raw, 'Stock mínimo', 0, 1000000)
        producto = Producto.objects.create(
            codigo_barras=codigo,
            nombre=nombre,
            categoria=categoria,
            precio_costo=costo,
            precio_venta=venta,
            stock_actual=entran,
            stock_minimo=minimo,
            unidades_por_bulto=bulto,
            activo=True,
        )
        MovimientoStock.objects.create(
            producto=producto, tipo='INGRESO', cantidad_delta=entran, observacion=detalle
        )
        return 'nuevo'

    try:
        pk = uuid.UUID(str(linea.get('id')))
    except ValueError:
        raise ValueError('producto inválido.')
    producto = Producto.objects.select_for_update().filter(pk=pk, activo=True).first()
    if producto is None:
        raise ValueError('el producto ya no existe o fue dado de baja.')
    campos = {
        'stock_actual': F('stock_actual') + entran,
        'precio_costo': costo,
        'unidades_por_bulto': bulto,
        'updated_at': timezone.now(),
    }
    venta_raw = linea.get('precio_venta')
    if venta_raw not in (None, ''):
        venta = _importe_positivo(venta_raw, 'Precio público')
        if venta != producto.precio_venta:
            campos['precio_venta'] = venta
    Producto.objects.filter(pk=producto.pk).update(**campos)
    MovimientoStock.objects.create(
        producto=producto, tipo='INGRESO', cantidad_delta=entran, observacion=detalle
    )
    return 'repuesto'


def _contexto_reposicion(lineas_previas=None, observacion=''):
    productos = Producto.objects.filter(activo=True, es_combo=False).select_related('categoria').order_by('nombre')
    return {
        'catalogo_json': [
            {
                'id': str(p.id),
                'codigo': p.codigo_barras or '',
                'nombre': p.nombre,
                'categoria': p.categoria.nombre if p.categoria else 'General',
                'costo': float(p.precio_costo),
                'precio': float(p.precio_venta),
                'stock': p.stock_actual,
                'bulto': p.unidades_por_bulto or 1,
            }
            for p in productos
        ],
        'categorias_json': [{'id': str(c.id), 'nombre': c.nombre} for c in Categoria.objects.all()],
        'lineas_previas': lineas_previas if isinstance(lineas_previas, list) else [],
        'observacion_previa': observacion,
    }


def vista_reponer_stock(request):
    if request.method == 'POST':
        observacion = request.POST.get('observacion', '').strip()[:100]
        try:
            lineas = json.loads(request.POST.get('lineas_json', '[]'))
        except json.JSONDecodeError:
            lineas = None
        if not isinstance(lineas, list):
            messages.error(request, 'No se pudieron leer las líneas de la compra.')
            return redirect('kiosco:reponer_stock')
        if not lineas:
            messages.warning(request, 'El ticket está vacío. Agregá al menos un producto.')
            return redirect('kiosco:reponer_stock')

        repuestos = creados = 0
        try:
            with transaction.atomic():
                for i, linea in enumerate(lineas, start=1):
                    if not isinstance(linea, dict):
                        raise ValueError(f'Línea {i}: datos inválidos.')
                    try:
                        resultado = _procesar_linea_reposicion(linea, observacion)
                    except ValueError as e:
                        ref = f'Línea {i}'
                        nombre = str(linea.get('nombre') or '').strip()
                        if nombre:
                            ref = f'{ref} ({nombre})'
                        raise ValueError(f'{ref}: {e}')
                    if resultado == 'nuevo':
                        creados += 1
                    else:
                        repuestos += 1
        except ValueError as e:
            # Se revierte todo; se vuelve a mostrar el ticket cargado para no perderlo.
            messages.error(request, f'No se pudo guardar la compra: {e}')
            return render(
                request, 'kiosco/reponer_stock.html', _contexto_reposicion(lineas, observacion)
            )

        programar_actualizacion_catalogo()
        txt_rep = _plural(repuestos, 'producto repuesto', 'productos repuestos')
        txt_nue = _plural(creados, 'producto nuevo dado de alta', 'productos nuevos dados de alta')
        messages.success(request, f'Compra registrada: {repuestos} {txt_rep} y {creados} {txt_nue}.')
        return redirect('kiosco:stock')

    return render(request, 'kiosco/reponer_stock.html', _contexto_reposicion())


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


# ------------------------------------------------------------------ gestión de categorías (AJAX)
def _json_error(mensaje, status=400):
    return JsonResponse({'ok': False, 'error': mensaje}, status=status)


def _uuid_o_none(valor):
    try:
        return uuid.UUID(str(valor).strip())
    except (ValueError, AttributeError):
        return None


def _categorias_con_total():
    """Todas las categorías con la cantidad de productos activos asignados."""
    qs = Categoria.objects.annotate(
        total=Count('productos', filter=Q(productos__activo=True))
    ).order_by('nombre')
    return [{'id': str(c.id), 'nombre': c.nombre, 'total': c.total} for c in qs]


@require_GET
def categorias_gestion(request):
    return JsonResponse({'ok': True, 'categorias': _categorias_con_total()})


@require_GET
def categoria_productos(request, categoria_id):
    categoria = get_object_or_404(Categoria, pk=categoria_id)
    productos = Producto.objects.filter(categoria=categoria, activo=True).order_by('nombre')
    return JsonResponse({
        'ok': True,
        'categoria': {'id': str(categoria.id), 'nombre': categoria.nombre},
        'productos': [
            {
                'id': str(p.id),
                'nombre': p.nombre,
                'codigo': p.codigo_barras or '',
                'combo': p.es_combo,
            }
            for p in productos
        ],
    })


@require_POST
def renombrar_categoria(request, categoria_id):
    categoria = get_object_or_404(Categoria, pk=categoria_id)
    nombre = request.POST.get('nombre', '').strip()
    if not nombre:
        return _json_error('El nombre de la categoría no puede estar vacío.')
    if len(nombre) > 100:
        return _json_error('El nombre no puede superar los 100 caracteres.')
    if Categoria.objects.filter(nombre__iexact=nombre).exclude(pk=categoria.pk).exists():
        return _json_error(f"Ya existe una categoría llamada '{nombre}'.")
    categoria.nombre = nombre
    categoria.save(update_fields=['nombre'])
    programar_actualizacion_catalogo()
    return JsonResponse({
        'ok': True,
        'categoria': {'id': str(categoria.id), 'nombre': categoria.nombre},
    })


@require_POST
def eliminar_categoria(request, categoria_id):
    """Elimina la categoría; sus productos quedan sin categoría (no se borra ninguno)."""
    categoria = get_object_or_404(Categoria, pk=categoria_id)
    nombre = categoria.nombre
    with transaction.atomic():
        liberados = Producto.objects.filter(categoria=categoria).update(
            categoria=None, updated_at=timezone.now()
        )
        categoria.delete()
    programar_actualizacion_catalogo()
    return JsonResponse({'ok': True, 'nombre': nombre, 'liberados': liberados})


@require_POST
def asignar_categoria_producto(request):
    """Asigna un producto a una categoría; con categoria_id vacío lo deja sin categoría."""
    producto_id = _uuid_o_none(request.POST.get('producto_id', ''))
    if producto_id is None:
        return _json_error('Producto inválido.')
    categoria = None
    categoria_raw = request.POST.get('categoria_id', '').strip()
    if categoria_raw:
        categoria_id = _uuid_o_none(categoria_raw)
        categoria = Categoria.objects.filter(pk=categoria_id).first() if categoria_id else None
        if categoria is None:
            return _json_error('La categoría ya no existe.', status=404)
    with transaction.atomic():
        producto = Producto.objects.select_for_update().filter(pk=producto_id, activo=True).first()
        if producto is None:
            return _json_error('El producto ya no existe o fue dado de baja.', status=404)
        producto.categoria = categoria
        producto.save(update_fields=['categoria', 'updated_at'])
    programar_actualizacion_catalogo()
    return JsonResponse({
        'ok': True,
        'producto_id': str(producto.id),
        'categoria_id': str(categoria.id) if categoria else '',
        'categoria_nombre': categoria.nombre if categoria else '',
        'categorias': _categorias_con_total(),
    })


# ------------------------------------------------------------------ acciones masivas sobre productos
REDONDEOS_MASIVO = {'0': 0, '10': 10, '50': 50, '100': 100}
LIMITE_IMPORTE = Decimal('100000000')


def _ids_seleccionados(request):
    try:
        crudos = json.loads(request.POST.get('ids', '[]'))
    except json.JSONDecodeError:
        raise ValueError('No se pudo leer la selección.')
    if not isinstance(crudos, list) or not crudos:
        raise ValueError('No hay productos seleccionados.')
    if len(crudos) > 5000:
        raise ValueError('Seleccionaste demasiados productos (máximo 5.000).')
    ids = set()
    for crudo in crudos:
        valor = _uuid_o_none(crudo)
        if valor is None:
            raise ValueError('La selección contiene productos inválidos.')
        ids.add(valor)
    return ids


def _porcentaje_masivo(valor):
    try:
        pct = Decimal(str(valor).strip().replace(',', '.'))
    except (InvalidOperation, ValueError):
        raise ValueError('Ingresá un porcentaje válido (ej: 5, 10 o -5).')
    if not pct.is_finite():
        raise ValueError('Ingresá un porcentaje válido (ej: 5, 10 o -5).')
    if pct <= Decimal('-100') or pct > Decimal('1000'):
        raise ValueError('El porcentaje debe ser mayor a -100 y hasta 1000.')
    return pct


def _aplicar_porcentaje(importe, pct):
    """importe + pct %, a 2 decimales (mitad hacia arriba)."""
    nuevo = importe * (Decimal('100') + pct) / Decimal('100')
    return nuevo.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def _redondear_a_multiplo(importe, multiplo, direccion):
    """Redondea a un múltiplo de $ multiplo (0 = sin redondeo). direccion: 'cercano' o 'arriba'."""
    importe = importe.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    if multiplo:
        m = Decimal(multiplo)
        modo = ROUND_CEILING if direccion == 'arriba' else ROUND_HALF_UP
        importe = (importe / m).to_integral_value(rounding=modo) * m
    return importe.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


@require_POST
def acciones_masivas_productos(request):
    """Acción masiva atómica sobre los productos marcados: categoria | activo | precio."""
    accion = request.POST.get('accion', '')
    try:
        ids = _ids_seleccionados(request)
        with transaction.atomic():
            qs = Producto.objects.select_for_update().filter(pk__in=ids)
            if accion != 'activo':
                qs = qs.filter(activo=True)
            productos = list(qs)
            if not productos:
                raise ValueError('Los productos seleccionados ya no existen o fueron dados de baja.')
            ahora = timezone.now()
            pks = [p.pk for p in productos]
            cantidad = len(productos)
            sufijo = '' if cantidad == 1 else 's'

            if accion == 'categoria':
                categoria = None
                categoria_raw = request.POST.get('categoria_id', '').strip()
                if categoria_raw:
                    categoria_id = _uuid_o_none(categoria_raw)
                    categoria = Categoria.objects.filter(pk=categoria_id).first() if categoria_id else None
                    if categoria is None:
                        raise ValueError('La categoría elegida ya no existe.')
                Producto.objects.filter(pk__in=pks).update(categoria=categoria, updated_at=ahora)
                destino = f"la categoría '{categoria.nombre}'" if categoria else 'sin categoría'
                mensaje = f'{cantidad} producto{sufijo} pasaron a {destino}.'

            elif accion == 'activo':
                valor = request.POST.get('valor', '')
                if valor not in ('0', '1'):
                    raise ValueError('Elegí si querés activar o desactivar los productos.')
                activo = valor == '1'
                Producto.objects.filter(pk__in=pks).update(activo=activo, updated_at=ahora)
                estado = 'activados' if activo else 'desactivados'
                mensaje = f'{cantidad} producto{sufijo} {estado}.'

            elif accion == 'precio':
                pct = _porcentaje_masivo(request.POST.get('porcentaje', ''))
                alcance = request.POST.get('alcance', 'venta')
                if alcance not in ('venta', 'costo_venta'):
                    raise ValueError('Alcance de ajuste inválido.')
                multiplo = REDONDEOS_MASIVO.get(request.POST.get('redondeo', '0'))
                if multiplo is None:
                    raise ValueError('Redondeo inválido.')
                direccion = request.POST.get('direccion', 'cercano')
                if direccion not in ('cercano', 'arriba'):
                    raise ValueError('Dirección de redondeo inválida.')
                if pct == 0 and not multiplo:
                    raise ValueError('Ingresá un porcentaje distinto de 0 o elegí un redondeo.')

                for p in productos:
                    nuevo_venta = _redondear_a_multiplo(
                        _aplicar_porcentaje(p.precio_venta, pct), multiplo, direccion
                    )
                    if nuevo_venta <= 0 or nuevo_venta >= LIMITE_IMPORTE:
                        raise ValueError(
                            f"El precio de '{p.nombre}' quedaría en $ {nuevo_venta:.2f}, fuera de rango."
                        )
                    p.precio_venta = nuevo_venta
                    # Un combo no tiene costo propio (se calcula con sus componentes)
                    if alcance == 'costo_venta' and not p.es_combo:
                        nuevo_costo = _aplicar_porcentaje(p.precio_costo, pct)
                        if nuevo_costo < 0 or nuevo_costo >= LIMITE_IMPORTE:
                            raise ValueError(
                                f"El costo de '{p.nombre}' quedaría en $ {nuevo_costo:.2f}, fuera de rango."
                            )
                        p.precio_costo = nuevo_costo
                    p.updated_at = ahora
                Producto.objects.bulk_update(
                    productos, ['precio_venta', 'precio_costo', 'updated_at']
                )
                signo = f'{pct.normalize():+f}'
                que = 'costo y precio de venta' if alcance == 'costo_venta' else 'precio de venta'
                mensaje = f'Ajuste de {signo}% en {que} aplicado a {cantidad} producto{sufijo}.'
                if multiplo:
                    mensaje += f' Precio de venta redondeado a múltiplos de $ {multiplo}.'

            else:
                raise ValueError('Acción masiva inválida.')
    except ValueError as e:
        return _json_error(str(e))

    programar_actualizacion_catalogo()
    messages.success(request, mensaje)
    return JsonResponse({'ok': True, 'mensaje': mensaje, 'afectados': cantidad})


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