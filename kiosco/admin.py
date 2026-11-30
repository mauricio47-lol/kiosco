from django.contrib import admin
from .models import Categoria, Producto, Venta, DetalleVenta, MovimientoStock
admin.site.register(Categoria)
admin.site.register(Producto)
admin.site.register(Venta)
admin.site.register(DetalleVenta)
admin.site.register(MovimientoStock)
