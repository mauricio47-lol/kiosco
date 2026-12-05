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


def _parsear_componentes(raw):
    """Devuelve {uuid_producto: cantidad}. Une filas repetidas. Lanza ValueError si es invalido."""
    try:
        data = json.loads(raw or "[]")
    except json.JSONDecodeError:
        raise ValueError("No se pudieron leer los componentes del combo.")
    if not isinstance(data, list) or not data:
        raise ValueError("El combo necesita al menos un componente.")
    comps = {}
    for n, fila in enumerate(data, start=1):
        if not isinstance(fila, dict):
            raise ValueError(f"Componente {n}: datos inválidos.")
        try:
            pid = uuid.UUID(str(fila.get("id")))
        except ValueError:
            raise ValueError(f"Componente {n}: producto inválido.")
        try:
            cantidad = int(fila.get("cantidad"))
        except (TypeError, ValueError):
            raise ValueError(f"Componente {n}: la cantidad debe ser un número entero.")
        if cantidad < 1 or cantidad > MAX_CANTIDAD_COMPONENTE:
            raise ValueError(f"Componente {n}: la cantidad debe estar entre 1 y {MAX_CANTIDAD_COMPONENTE}.")
        comps[pid] = comps.get(pid, 0) + cantidad
    return comps


def _items_desde_raw(raw):
    """Componentes tal como llegaron (para volver a mostrarlos si el formulario tiene errores)."""
    try:
        data = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    return [
        {"id": str(f.get("id")), "cantidad": f.get("cantidad", 1)}
        for f in data
        if isinstance(f, dict)
    ]


def _es_uuid(valor):
    try:
        uuid.UUID(str(valor))
    except ValueError:
        return False
    return True


def _categoria_por_defecto():
    for nombre in ("Combos", "Promos"):
        cat = Categoria.objects.filter(nombre__iexact=nombre).first()
        if cat:
            return cat
    return None


def _guardar_combo(datos, comps, combo=None):
    """Crea o actualiza el combo y sus componentes de forma atomica.
    Guarda precio_costo = costo_calculado para mantener consistentes los reportes de ganancia."""
    with transaction.atomic():
        productos = {
            p.pk: p
            for p in Producto.objects.select_for_update().filter(pk__in=list(comps), es_combo=False)
        }
        if len(productos) != len(comps):
            raise ValueError("Algún componente no existe o es un combo (no se permiten combos anidados).")
        previos = set(combo.items_combo.values_list("producto_id", flat=True)) if combo else set()
        for pid, p in productos.items():
            if not p.activo and pid not in previos:
                raise ValueError(f"'{p.nombre}' está dado de baja y no se puede agregar al combo.")

        if combo is None:
            combo = Producto(es_combo=True, stock_actual=0, stock_minimo=0)
        combo.nombre = datos["nombre"]
        combo.categoria = datos.get("categoria")
        combo.codigo_barras = datos.get("codigo_barras") or None
        combo.fecha_vencimiento_combo = datos.get("fecha_vencimiento_combo")
        combo.precio_venta = datos["precio_venta"]
        combo.activo = bool(datos.get("activo"))
        combo.es_combo = True
        combo.save()

        combo.items_combo.all().delete()
        ComboItem.objects.bulk_create(
            [ComboItem(combo=combo, producto=productos[pid], cantidad=cant) for pid, cant in comps.items()]
        )

        costo = sum(
            ((productos[pid].precio_costo or Decimal("0")) * cant for pid, cant in comps.items()),
            Decimal("0"),
        ).quantize(Decimal("0.01"))
        combo.precio_costo = costo
        combo.save(update_fields=["precio_costo", "updated_at"])
    return combo


def _catalogo_componentes(ids_extra):
    qs = Producto.objects.filter(Q(activo=True, es_combo=False) | Q(pk__in=ids_extra, es_combo=False))
    return [
        {
            "id": str(p.id),
            "codigo": p.codigo_barras or "",
            "nombre": p.nombre,
            "costo": float(p.precio_costo or 0),
            "precio": float(p.precio_venta or 0),
            "stock": p.stock_actual,
        }
        for p in qs.order_by("nombre")
    ]


def _vista_combo(request, combo):
    siguiente = _next_seguro(request)

    if request.method == "POST":
        raw = request.POST.get("componentes_json", "[]")
        form = ComboForm(request.POST, combo=combo)
        items = _items_desde_raw(raw)
        if form.is_valid():
            try:
                comps = _parsear_componentes(raw)
                guardado = _guardar_combo(form.cleaned_data, comps, combo)
            except ValueError as e:
                form.add_error(None, str(e))
            else:
                programar_actualizacion_catalogo()
                accion = "actualizado" if combo else "creado"
                messages.success(request, f"Combo '{guardado.nombre}' {accion} correctamente.")
                return redirect(siguiente)
    else:
        if combo:
            form = ComboForm(
                combo=combo,
                initial={
                    "nombre": combo.nombre,
                    "categoria": combo.categoria_id,
                    "codigo_barras": combo.codigo_barras or "",
                    "fecha_vencimiento_combo": combo.fecha_vencimiento_combo,
                    "precio_venta": combo.precio_venta,
                    "activo": combo.activo,
                },
            )
            items = [
                {"id": str(i.producto_id), "cantidad": i.cantidad}
                for i in combo.items_combo.all().order_by("producto__nombre")
            ]
        else:
            form = ComboForm(initial={"activo": True, "categoria": _categoria_por_defecto()})
            items = []

    ids_extra = [i["id"] for i in items if _es_uuid(i["id"])]
    return render(
        request,
        "kiosco/combo_form.html",
        {
            "form": form,
            "combo": combo,
            "siguiente": siguiente,
            "catalogo_json": _catalogo_componentes(ids_extra),
            "items_json": items,
        },
    )


@require_http_methods(["GET", "POST"])
def crear_combo(request):
    return _vista_combo(request, None)


@require_http_methods(["GET", "POST"])
def editar_combo(request, pk):
    combo = get_object_or_404(Producto, pk=pk, es_combo=True)
    return _vista_combo(request, combo)
