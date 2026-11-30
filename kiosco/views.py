from django.contrib import messages
from django.db import transaction
from django.db.models import F, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST
from .forms import ProductoForm
from .models import MovimientoStock, Producto, Categoria


def vista_caja(request):
    return render(request, "kiosco/provisional.html", {"titulo": "Caja"})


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