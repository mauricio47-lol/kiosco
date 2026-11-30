from django.urls import path
from . import views

app_name = "kiosco"

urlpatterns = [
    path("", views.vista_caja, name="caja"),
    path("stock/", views.vista_stock, name="stock"),
    path("stock/ajustar/<uuid:producto_id>/", views.ajustar_stock, name="ajustar_stock"),
    path("stock/categoria/nueva/", views.crear_categoria, name="crear_categoria"),
    path("gastos/", views.vista_gastos, name="gastos"),
    path("cierre/", views.vista_cierre, name="cierre"),
]