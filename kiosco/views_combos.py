import json
import uuid
from decimal import Decimal

from django.contrib import messages
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from .excel_catalogo import programar_actualizacion_catalogo
from .forms_combos import ComboForm
from .models import Categoria, ComboItem, Producto
from .views import _next_seguro

MAX_CANTIDAD_COMPONENTE = 10000


def _grupos_desde_raw(raw):
    """Renglones tal como llegaron: [{cantidad, etiqueta, productos:[ids]}] (acepta el formato
    viejo {id, cantidad}). Devuelve (lista_cruda_segura, error|None) sin validar contra la BD."""
    try:
        data = json.loads(raw or '[]')
    except json.JSONDecodeError:
        return [], 'No se pudieron leer los renglones del combo.'
    if not isinstance(data, list):
        return [], 'No se pudieron leer los renglones del combo.'
    grupos = []
    for fila in data:
        if not isinstance(fila, dict):
            continue
        ids = fila.get('productos')
        if ids is None and fila.get('id') is not None:
            ids = [fila.get('id')]
        grupos.append({
            'cantidad': fila.get('cantidad', 1),
            'etiqueta': str(fila.get('etiqueta') or '').strip()[:80],
            'productos': [str(i) for i in ids] if isinstance(ids, list) else [],
        })
    return grupos, None


def _parsear_grupos(raw):
    """Valida los renglones. Devuelve [{cantidad, etiqueta, productos:[UUID]}]. ValueError si falla."""
    crudos, error = _grupos_desde_raw(raw)
    if error:
        raise ValueError(error)
    if not crudos:
        raise ValueError('El combo necesita al menos un renglón.')
    grupos = []
    for n, g in enumerate(crudos, start=1):
        try:
            cantidad = int(g['cantidad'])
        except (TypeError, ValueError):
            raise ValueError(f'Renglón {n}: la cantidad debe ser un número entero.')
        if cantidad < 1 or cantidad > MAX_CANTIDAD_COMPONENTE:
            raise ValueError(f'Renglón {n}: la cantidad debe estar entre 1 y {MAX_CANTIDAD_COMPONENTE}.')
        ids = []
        for pid in g['productos']:
            try:
                u = uuid.UUID(pid)
            except ValueError:
                raise ValueError(f'Renglón {n}: producto inválido.')
            if u not in ids:
                ids.append(u)
        if not ids:
            raise ValueError(f'Renglón {n}: agregá al menos un producto.')
        grupos.append({'cantidad': cantidad, 'etiqueta': g['etiqueta'], 'productos': ids})
    return grupos


def _es_uuid(valor):
    try:
        uuid.UUID(str(valor))
    except ValueError:
        return False
    return True


def _categoria_por_defecto():
    for nombre in ('Combos', 'Promos'):
        cat = Categoria.objects.filter(nombre__iexact=nombre).first()
        if cat:
            return cat
    return None


def _guardar_combo(datos, grupos, combo=None):
    """Crea o actualiza el combo y sus renglones de forma atomica.
    Guarda precio_costo = costo_calculado (mayor costo por renglón x cantidad)."""
    with transaction.atomic():
        todos = {pid for g in grupos for pid in g['productos']}
        productos = {
            p.pk: p
            for p in Producto.objects.select_for_update().filter(pk__in=list(todos), es_combo=False)
        }
        if len(productos) != len(todos):
            raise ValueError('Algún producto no existe o es un combo (no se permiten combos anidados).')
        previos = set()
        if combo:
            for it in combo.items_combo.all():
                previos.update(o.pk for o in it.opciones_lista())
        for pid, p in productos.items():
            if not p.activo and pid not in previos:
                raise ValueError(f"'{p.nombre}' está dado de baja y no se puede agregar al combo.")

        if combo is None:
            combo = Producto(es_combo=True, stock_actual=0, stock_minimo=0)
        combo.nombre = datos['nombre']
        combo.categoria = datos.get('categoria')
        combo.codigo_barras = datos.get('codigo_barras') or None
        combo.fecha_vencimiento_combo = datos.get('fecha_vencimiento_combo')
        combo.precio_venta = datos['precio_venta']
        combo.activo = bool(datos.get('activo'))
        combo.es_combo = True
        combo.save()

        combo.items_combo.all().delete()
        costo = Decimal('0')
        for g in grupos:
            opciones = [productos[pid] for pid in g['productos']]
            item = ComboItem.objects.create(
                combo=combo,
                producto=opciones[0],  # espejo de la primera opción (compatibilidad)
                cantidad=g['cantidad'],
                etiqueta_grupo=g['etiqueta'],
            )
            item.productos_opciones.set(opciones)
            costo += max((o.precio_costo or Decimal('0')) for o in opciones) * g['cantidad']
        combo.precio_costo = costo.quantize(Decimal('0.01'))
        combo.save(update_fields=['precio_costo', 'updated_at'])
    return combo


def _catalogo_componentes(ids_extra):
    qs = Producto.objects.filter(Q(activo=True, es_combo=False) | Q(pk__in=ids_extra, es_combo=False))
    return [
        {
            'id': str(p.id),
            'codigo': p.codigo_barras or '',
            'nombre': p.nombre,
            'cat': str(p.categoria_id or ''),
            'activo': p.activo,
            'costo': float(p.precio_costo or 0),
            'precio': float(p.precio_venta or 0),
            'stock': p.stock_actual,
        }
        for p in qs.order_by('nombre')
    ]


def _vista_combo(request, combo):
    siguiente = _next_seguro(request)

    if request.method == 'POST':
        raw = request.POST.get('componentes_json', '[]')
        form = ComboForm(request.POST, combo=combo)
        items, _ = _grupos_desde_raw(raw)
        if form.is_valid():
            try:
                grupos = _parsear_grupos(raw)
                guardado = _guardar_combo(form.cleaned_data, grupos, combo)
            except ValueError as e:
                form.add_error(None, str(e))
            else:
                programar_actualizacion_catalogo()
                accion = 'actualizado' if combo else 'creado'
                messages.success(request, f"Combo '{guardado.nombre}' {accion} correctamente.")
                return redirect(siguiente)
    else:
        if combo:
            form = ComboForm(
                combo=combo,
                initial={
                    'nombre': combo.nombre,
                    'categoria': combo.categoria_id,
                    'codigo_barras': combo.codigo_barras or '',
                    'fecha_vencimiento_combo': combo.fecha_vencimiento_combo,
                    'precio_venta': combo.precio_venta,
                    'activo': combo.activo,
                },
            )
            items = [
                {
                    'cantidad': i.cantidad,
                    'etiqueta': i.etiqueta_grupo,
                    'productos': [str(o.pk) for o in i.opciones_lista()],
                }
                for i in combo.items_combo.all()
            ]
        else:
            form = ComboForm(initial={'activo': True, 'categoria': _categoria_por_defecto()})
            items = []

    ids_extra = [pid for g in items for pid in g['productos'] if _es_uuid(pid)]
    categorias = [{'id': str(c.id), 'nombre': c.nombre} for c in Categoria.objects.all()]
    return render(
        request,
        'kiosco/combo_form.html',
        {
            'form': form,
            'combo': combo,
            'siguiente': siguiente,
            'catalogo_json': _catalogo_componentes(ids_extra),
            'categorias_json': categorias,
            'items_json': items,
        },
    )


@require_http_methods(['GET', 'POST'])
def crear_combo(request):
    return _vista_combo(request, None)


@require_http_methods(['GET', 'POST'])
def editar_combo(request, pk):
    combo = get_object_or_404(Producto, pk=pk, es_combo=True)
    return _vista_combo(request, combo)
