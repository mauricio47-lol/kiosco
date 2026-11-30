from django.urls import path
from . import views

app_name = "kiosco"

urlpatterns = [
    path("", views.vista_inicio, name="inicio"),
    path("caja/", views.vista_caja, name="caja"),
    path("productos/", views.vista_stock, name="stock"),
    path("productos/ajustar/<uuid:producto_id>/", views.ajustar_stock, name="ajustar_stock"),
    path("productos/editar/<uuid:producto_id>/", views.editar_producto, name="editar_producto"),
    path("productos/baja/<uuid:producto_id>/", views.bajar_producto, name="bajar_producto"),
    path("productos/categoria/nueva/", views.crear_categoria, name="crear_categoria"),
    path("ventas/", views.vista_ventas, name="ventas"),
    path("cierre/", views.vista_cierre, name="cierre"),
]