import json
import unicodedata
from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from .excel_caja import programar_actualizacion_por_venta, programar_actualizacion_turno
from .excel_catalogo import programar_actualizacion_catalogo
from .combos_utils import ajustar_detalle_combo, devolver_parte_detalle
from .pago_mixto import parsear_montos_mixto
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


def _referencia_turno(t):
    """'Tarde · 03/12' (fecha local de apertura) o '' si no hay turno."""
    if not t:
        return ''
    return f"{t.get_nombre_display()} · {timezone.localtime(t.abierto_en):%d/%m}"


def _filtrar_por_turno(base, opcion, t_abierto, t_ultimo):
    """'abierto': ventas desde la apertura del turno abierto.
    'ultimo': ventas entre apertura y cierre del último turno cerrado.
    Si el turno no existe, queryset vacío."""
    if opcion == 'abierto':
        if t_abierto:
            return base.filter(turno=t_abierto)
        return base.none()
    if t_ultimo:
        return base.filter(turno=t_ultimo)
    return base.none()


def _etiqueta_turno(t):
    """'03/12/2026 · Tarde · Cerrado' (fecha local de apertura)."""
    return f"{timezone.localtime(t.abierto_en):%d/%m/%Y} · {t.get_nombre_display()} · {t.get_estado_display()}"


def _turnos_asignables():
    """Turno abierto actual + los últimos turnos cerrados, para el selector 'Turno asignado'."""
    abiertos = list(Turno.objects.filter(estado='ABIERTO').order_by('-abierto_en'))
    cerrados = list(Turno.objects.filter(estado='CERRADO').order_by('-cerrado_en', '-abierto_en')[:15])
    return [{'id': str(t.pk), 'etiqueta': _etiqueta_turno(t)} for t in abiertos + cerrados]


def _turno_desde_post(request, venta):
    """(cambia, turno_nuevo). Si el formulario no trae 'turno' no cambia nada; '' = sin turno."""
    if 'turno' not in request.POST:
        return False, venta.turno
    valor = request.POST.get('turno', '').strip()
    if not valor:
        nuevo = None
    else:
        try:
            nuevo = Turno.objects.get(pk=valor)
        except (Turno.DoesNotExist, ValueError, ValidationError):
            raise ValueError('El turno elegido no existe.')
    nuevo_id = nuevo.pk if nuevo else None
    return nuevo_id != venta.turno_id, nuevo


def _regenerar_excel_turnos(*turnos):
    """Regenera la pestaña de caja de cada turno indicado (ignora None)."""
    for t in turnos:
        if t is not None:
            programar_actualizacion_turno(t)


def _reasignar_turno(request, venta, destino):
    """Solo cambia el turno de la venta (desde Detalle o Editar) y actualiza el Excel de ambos turnos."""
    try:
        cambia, nuevo = _turno_desde_post(request, venta)
    except ValueError as e:
        messages.error(request, str(e))
        return redirect(destino)
    if not cambia:
        messages.info(request, 'La venta ya estaba asignada a ese turno.')
        return redirect(destino)
    anterior = venta.turno
    venta.turno = nuevo
    venta.sincronizado = False
    venta.save(update_fields=['turno', 'sincronizado'])
    _regenerar_excel_turnos(anterior, nuevo)
    if nuevo:
        messages.success(request, 'Venta asignada al turno ' + _etiqueta_turno(nuevo) + '.')
    else:
        messages.success(request, 'Se quito el turno de la venta.')
    return redirect(destino)


def vista_ventas(request):
    query = request.GET.get('q', '').strip()
    metodo = request.GET.get('metodo', '').strip()
    if metodo not in dict(Venta.METODOS_PAGO):
        metodo = ''
    desde = _fecha(request.GET.get('desde', '').strip())
    hasta = _fecha(request.GET.get('hasta', '').strip())
    mostrar_anuladas = request.GET.get('anuladas') == '1'
    turno_filtro = request.GET.get('turno', '').strip().lower()
    if turno_filtro not in ('abierto', 'ultimo'):
        turno_filtro = ''
    t_abierto = Turno.objects.filter(estado='ABIERTO').order_by('-abierto_en').first()
    t_ultimo = Turno.objects.filter(estado='CERRADO').order_by('-cerrado_en', '-abierto_en').first()

    base = Venta.objects.all()
    if metodo:
        base = base.filter(metodo_pago=metodo)
    if turno_filtro:
        # Con turno elegido NO se aplican desde/hasta: un turno nocturno puede cruzar la medianoche.
        base = _filtrar_por_turno(base, turno_filtro, t_abierto, t_ultimo)
    else:
        if desde:
            base = base.filter(fecha_hora__date__gte=desde)
        if hasta:
            base = base.filter(fecha_hora__date__lte=hasta)
    if query:
        ids = _ids_por_producto(base, query)
        if ids is not None:
            # Tambien se busca por ID de venta (inicio del UUID, con o sin guiones)
            q_id = query.lower().replace('-', '')
            if len(q_id) >= 4 and all(c in '0123456789abcdef' for c in q_id):
                ids = set(ids) | {
                    pk for pk in base.values_list('pk', flat=True) if pk.hex.startswith(q_id)
                }
            base = base.filter(pk__in=ids)

    cobradas_qs = base.filter(estado='COBRADA')
    cantidad_cobradas = cobradas_qs.count()
    # Las ventas mixtas aportan su parte a cada total (efectivo / transferencia)
    agregados = cobradas_qs.aggregate(
        t=Sum('total'), ef=Sum('monto_efectivo'), tr=Sum('monto_transferencia')
    )
    total_recaudado = agregados['t'] or Decimal('0.00')
    total_efectivo = agregados['ef'] or Decimal('0.00')
    total_transferencia = agregados['tr'] or Decimal('0.00')

    # Las anuladas se ocultan por defecto; solo aparecen si se pide con el boton
    ventas_qs = base if mostrar_anuladas else cobradas_qs
    total_filtradas = ventas_qs.count()
    ventas = list(ventas_qs.select_related('turno').order_by('-fecha_hora')[:LIMITE_VENTAS])

    detalles = (
        DetalleVenta.objects.filter(venta__in=ventas)
        .select_related('producto')
        .order_by('producto__nombre')
    )
    por_venta = {}
    for d in detalles:
        por_venta.setdefault(d.venta_id, []).append({
            'id': str(d.id),
            'nombre': d.producto.nombre + (' (' + d.detalle_variante + ')' if d.detalle_variante else ''),
            'cantidad': d.cantidad,
            'precio_unitario': float(d.precio_unitario),
            'subtotal': float(d.subtotal),
            'maximo': d.cantidad + (
                0 if d.detalle_variante else (d.producto.stock_disponible if d.producto.es_combo else d.producto.stock_actual)
            ),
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
        'desde': desde.isoformat() if desde and not turno_filtro else '',
        'hasta': hasta.isoformat() if hasta and not turno_filtro else '',
        'mostrar_anuladas': mostrar_anuladas,
        'turno_filtro': turno_filtro,
        'ref_abierto': _referencia_turno(t_abierto),
        'ref_ultimo': _referencia_turno(t_ultimo),
        'metodos_pago': Venta.METODOS_PAGO,
        'total_recaudado': total_recaudado,
        'total_efectivo': total_efectivo,
        'total_transferencia': total_transferencia,
        'cantidad_cobradas': cantidad_cobradas,
        'turnos_asignables': _turnos_asignables(),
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

    if request.POST.get('solo_turno') == '1':
        return _reasignar_turno(request, venta, destino)

    metodo = request.POST.get('metodo_pago', venta.metodo_pago)
    if metodo not in dict(Venta.METODOS_PAGO):
        metodo = venta.metodo_pago

    cambia_turno = False
    turno_nuevo = venta.turno
    turno_anterior = venta.turno

    try:
        cambia_turno, turno_nuevo = _turno_desde_post(request, venta)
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

                if delta != 0 and d.producto.es_combo:
                    # Combo: el stock se mueve en los componentes (delta>0 = se venden mas)
                    ajustar_detalle_combo(d, nueva, 'Edicion de venta #' + str(venta.id)[:8])
                elif delta != 0:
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
                    d.save(update_fields=['cantidad', 'subtotal', 'opciones_combo_json', 'detalle_variante'])
                total += d.precio_unitario * nueva

            venta.metodo_pago = metodo
            venta.total = total
            if metodo == 'MIXTO':
                # Los dos montos deben ser > 0 y sumar el total actualizado de la venta
                venta.monto_efectivo, venta.monto_transferencia = parsear_montos_mixto(
                    request.POST.get('monto_efectivo'),
                    request.POST.get('monto_transferencia'),
                    total,
                )
            campos = ['metodo_pago', 'total', 'monto_efectivo', 'monto_transferencia', 'sincronizado']
            if cambia_turno:
                venta.turno = turno_nuevo
                campos.append('turno')
            venta.sincronizado = False
            venta.save(update_fields=campos)
    except ValueError as e:
        messages.error(request, 'No se pudo editar la venta: ' + str(e))
        return redirect(destino)

    programar_actualizacion_catalogo()
    programar_actualizacion_por_venta(venta)
    if cambia_turno:
        # La venta salió del turno anterior: su pestaña también hay que regenerarla
        _regenerar_excel_turnos(turno_anterior)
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
            if detalle.producto.es_combo:
                # Un combo no tiene stock propio: se devuelve a cada componente
                devolver_parte_detalle(
                    detalle,
                    detalle.cantidad,
                    'INGRESO',
                    'Devolucion por anulacion Venta #' + str(venta.id)[:8],
                )
                continue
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
