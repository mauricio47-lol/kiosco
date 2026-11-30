import json
from decimal import Decimal

from django.contrib import messages
from django.db import transaction
from django.db.models import F, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .forms import ProductoForm
from .models import Categoria, DetalleVenta, MovimientoStock, Producto, Venta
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

            messages.success(request, f"Venta cobrada por $ {total_venta:.2f} ({venta.get_metodo_pago_display()}).")
            return redirect(f"{reverse('kiosco:caja')}?venta_ok=1")

        except (Producto.DoesNotExist, ValueError, KeyError) as e:
            messages.error(request, f"No se pudo completar la venta: {e}")
            return redirect("kiosco:caja")

    # Petición GET: preparamos el catálogo activo para la pantalla
    productos = Producto.objects.filter(activo=True).select_related("categoria").order_by("nombre")
    catalogo_json = [
        {
            "id": str(p.id),
            "codigo": p.codigo_barras,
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
            messages.success(request, f"Producto '{producto.nombre}' agregado correctamente.")
            return redirect("kiosco:stock")

    query = request.GET.get("q", "").strip()
    productos = Producto.objects.filter(activo=True).select_related("categoria")
    if query:
        productos = productos.filter(
            Q(nombre__icontains=query)
            | Q(codigo_barras__icontains=query)
            | Q(categoria__nombre__icontains=query)
        )

    stock_bajo_count = Producto.objects.filter(
        activo=True, stock_actual__lte=F("stock_minimo")
    ).count()

    return render(
        request,
        "kiosco/stock.html",
        {
            "form": form,
            "productos": productos,
            "query": query,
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


def vista_gastos(request):
    return render(request, "kiosco/provisional.html", {"titulo": "Gastos"})


def vista_cierre(request):
    return render(request, "kiosco/provisional.html", {"titulo": "Cierre"})

def vista_inicio(request):
    return render(request, "kiosco/provisional.html", {"titulo": "Inicio"})


def vista_ventas(request):
    return render(request, "kiosco/provisional.html", {"titulo": "Historial de Ventas"})