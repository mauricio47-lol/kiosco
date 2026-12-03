import json
import unicodedata
from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.db import transaction
from django.db.models import F, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from .excel_caja import programar_actualizacion_por_venta
from .excel_catalogo import programar_actualizacion_catalogo
from .models import DetalleVenta, MovimientoStock, Producto, Venta
from .models_turnos import Turno

LIMITE_VENTAS = 200


def _normalizar(texto):
    """Minusculas y sin tildes, para buscar sin importar acentos."""
    s = unicodedata.normalize('NFD', (texto or '').lower())
    s = ''.join(c for c in s if unicodedata.category(c) != 'Mn')
    return ' '.join(s.split())


def _fecha(valor):
    try:
        return date.fromisoformat(valor)
    except (TypeError, ValueError):
        return None


def _ids_por_producto(base, consulta):
    """Ids de ventas cuyos productos coinciden con la busqueda.

    Primero se buscan coincidencias por inicio de palabra ('tita' no trae 'galletitas');
    si no hay ninguna, se busca en cualquier parte del nombre.
    """
    tokens = _normalizar(consulta).split()
    if not tokens:
        return None

    nombres_por_venta = {}
    pares = DetalleVenta.objects.filter(venta__in=base).values_list('venta_id', 'producto__nombre')
    for venta_id, nombre in pares:
        nombres_por_venta.setdefault(venta_id, []).append(_normalizar(nombre))

    def coincide(nombres, por_palabra):
        for token in tokens:
            if por_palabra:
                ok = any(w.startswith(token) for n in nombres for w in n.split())
            else:
                ok = any(token in n for n in nombres)
            if not ok:
                return False
        return True

    ids = [vid for vid, noms in nombres_por_venta.items() if coincide(noms, True)]
    if not ids:
        ids = [vid for vid, noms in nombres_por_venta.items() if coincide(noms, False)]
    return ids


def _filtrar_por_turno(base, nombre, desde=None, hasta=None):
    """Ventas cuyo fecha_hora cae dentro de algún turno con ese nombre.

    Venta se vincula con Turno por rango horario (abierto_en .. cerrado_en o ahora).
    Si hay desde/hasta, solo se consideran los turnos que tocan ese período.
    Sin turnos cargados con ese nombre, devuelve un queryset vacío.
    """
    turnos = Turno.objects.filter(nombre=nombre)
    if desde:
        turnos = turnos.filter(Q(cerrado_en__isnull=True) | Q(cerrado_en__date__gte=desde))
    if hasta:
        turnos = turnos.filter(abierto_en__date__lte=hasta)

    ahora = timezone.now()
    intervalos = Q()
    for t in turnos:
        intervalos |= Q(fecha_hora__gte=t.abierto_en, fecha_hora__lte=t.cerrado_en or ahora)
    if not intervalos:
        return base.none()
    return base.filter(intervalos)


def vista_ventas(request):
    query = request.GET.get('q', '').strip()
    metodo = request.GET.get('metodo', '').strip()
    if metodo not in dict(Venta.METODOS_PAGO):
        metodo = ''
    desde = _fecha(request.GET.get('desde', '').strip())
    hasta = _fecha(request.GET.get('hasta', '').strip())
    mostrar_anuladas = request.GET.get('anuladas') == '1'
    turno_filtro = request.GET.get('turno', '').strip().upper()
    if turno_filtro not in dict(Turno.NOMBRES):
        turno_filtro = ''

    base = Venta.objects.all()
    if metodo:
        base = base.filter(metodo_pago=metodo)
    if desde:
        base = base.filter(fecha_hora__date__gte=desde)
    if hasta:
        base = base.filter(fecha_hora__date__lte=hasta)
    if turno_filtro:
        base = _filtrar_por_turno(base, turno_filtro, desde, hasta)
    if query:
        ids = _ids_por_producto(base, query)
        if ids is not None:
            base = base.filter(pk__in=ids)

    cobradas_qs = base.filter(estado='COBRADA')
    cantidad_cobradas = cobradas_qs.count()
    total_recaudado = cobradas_qs.aggregate(t=Sum('total'))['t'] or Decimal('0.00')

    # Las anuladas se ocultan por defecto; solo aparecen si se pide con el boton
    ventas_qs = base if mostrar_anuladas else cobradas_qs
    total_filtradas = ventas_qs.count()
    ventas = list(ventas_qs.order_by('-fecha_hora')[:LIMITE_VENTAS])

    detalles = (
        DetalleVenta.objects.filter(venta__in=ventas)
        .select_related('producto')
        .order_by('producto__nombre')
    )
    por_venta = {}
    for d in detalles:
        por_venta.setdefault(d.venta_id, []).append({
            'id': str(d.id),
            'nombre': d.producto.nombre,
            'cantidad': d.cantidad,
            'precio_unitario': float(d.precio_unitario),
            'subtotal': float(d.subtotal),
            'maximo': d.cantidad + d.producto.stock_actual,
        })

    for v in ventas:
        items = por_venta.get(v.id, [])
        v.items_detalle = items
        v.items_json = json.dumps(items)
        v.resumen_productos = ', '.join(
            i['nombre'] + (' x' + str(i['cantidad']) if i['cantidad'] > 1 else '')
            for i in items
        )

    contexto = {
        'ventas': ventas,
        'total_filtradas': total_filtradas,
        'query': query,
        'metodo': metodo,
        'desde': desde.isoformat() if desde else '',
        'hasta': hasta.isoformat() if hasta else '',
        'mostrar_anuladas': mostrar_anuladas,
        'turno_filtro': turno_filtro,
        'turnos_filtro': Turno.NOMBRES,
        'metodos_pago': Venta.METODOS_PAGO,
        'total_recaudado': total_recaudado,
        'cantidad_cobradas': cantidad_cobradas,
    }

    # Los filtros piden solo la tabla (sin recargar toda la pagina)
    if request.GET.get('parcial') == '1':
        return render(request, 'kiosco/_ventas_tabla.html', contexto)
    return render(request, 'kiosco/ventas.html', contexto)


def _destino(request):
    siguiente = request.POST.get('next', '')
    if siguiente and url_has_allowed_host_and_scheme(siguiente, allowed_hosts={request.get_host()}):
        return siguiente
    return reverse('kiosco:ventas')


@require_POST
def editar_venta(request, venta_id):
    """Cambia la forma de pago y/o las cantidades de una venta cobrada.

    El stock se ajusta solo con la diferencia. Con cantidad 0 el producto sale de la venta.
    """
    venta = get_object_or_404(Venta, pk=venta_id)
    destino = _destino(request)

    if venta.estado != 'COBRADA':
        messages.warning(request, 'Solo se pueden editar ventas cobradas.')
        return redirect(destino)

    metodo = request.POST.get('metodo_pago', venta.metodo_pago)
    if metodo not in dict(Venta.METODOS_PAGO):
        metodo = venta.metodo_pago

    try:
        with transaction.atomic():
            detalles = list(DetalleVenta.objects.filter(venta=venta).select_related('producto'))

            cantidades = {}
            for d in detalles:
                try:
                    cantidad = int(request.POST.get('cant_' + str(d.id), d.cantidad))
                except (TypeError, ValueError):
                    raise ValueError('Cantidad invalida para ' + d.producto.nombre + '.')
                if cantidad < 0:
                    raise ValueError('La cantidad de ' + d.producto.nombre + ' no puede ser negativa.')
                cantidades[d.id] = cantidad

            if not any(c > 0 for c in cantidades.values()):
                raise ValueError('La venta tiene que quedar con al menos un producto. Si queres cancelarla, usa Anular.')

            total = Decimal('0.00')
            for d in detalles:
                nueva = cantidades[d.id]
                delta = nueva - d.cantidad

                if delta != 0:
                    producto = Producto.objects.select_for_update().get(pk=d.producto_id)
                    if delta > 0 and producto.stock_actual < delta:
                        raise ValueError(
                            "Stock insuficiente para '" + producto.nombre + "' (disponible: " + str(producto.stock_actual) + ').'
                        )
                    Producto.objects.filter(pk=producto.pk).update(
                        stock_actual=F('stock_actual') - delta,
                        updated_at=timezone.now(),
                    )
                    MovimientoStock.objects.create(
                        producto=producto,
                        tipo='AJUSTE',
                        cantidad_delta=-delta,
                        observacion='Edicion de venta #' + str(venta.id)[:8],
                    )

                if nueva == 0:
                    d.delete()
                    continue

                if delta != 0:
                    d.cantidad = nueva
                    d.subtotal = d.precio_unitario * nueva
                    d.save(update_fields=['cantidad', 'subtotal'])
                total += d.precio_unitario * nueva

            venta.metodo_pago = metodo
            venta.total = total
            venta.sincronizado = False
            venta.save(update_fields=['metodo_pago', 'total', 'sincronizado'])
    except ValueError as e:
        messages.error(request, 'No se pudo editar la venta: ' + str(e))
        return redirect(destino)

    programar_actualizacion_catalogo()
    programar_actualizacion_por_venta(venta)
    messages.success(request, 'Venta actualizada correctamente.')
    return redirect(destino)


@require_POST
def anular_venta(request, venta_id):
    """Anula la venta y devuelve el stock. Vuelve a la pagina con los mismos filtros (next)."""
    venta = get_object_or_404(Venta, pk=venta_id)
    destino = _destino(request)

    if venta.estado == 'ANULADA':
        messages.warning(request, 'Esta venta ya se encontraba anulada.')
        return redirect(destino)

    with transaction.atomic():
        detalles = DetalleVenta.objects.filter(venta=venta).select_related('producto')
        for detalle in detalles:
            Producto.objects.filter(pk=detalle.producto_id).update(
                stock_actual=F('stock_actual') + detalle.cantidad,
                updated_at=timezone.now(),
            )
            MovimientoStock.objects.create(
                producto=detalle.producto,
                tipo='INGRESO',
                cantidad_delta=detalle.cantidad,
                observacion='Devolucion por anulacion Venta #' + str(venta.id)[:8],
            )

        venta.estado = 'ANULADA'
        venta.sincronizado = False
        venta.save(update_fields=['estado', 'sincronizado'])

    programar_actualizacion_catalogo()
    programar_actualizacion_por_venta(venta)
    messages.info(request, 'Venta #' + str(venta.id)[:8] + ' anulada y stock restaurado.')
    return redirect(destino)
