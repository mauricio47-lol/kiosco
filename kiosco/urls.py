from django.urls import path
from . import views, views_combos, views_excel, views_mesas, views_mesas_cobro, views_mesas_detalle, views_turnos, views_ventas

app_name = "kiosco"

urlpatterns = [
    path("", views.vista_inicio, name="inicio"),
    path("caja/", views.vista_caja, name="caja"),
    path("mesas/", views_mesas.vista_mesas, name="mesas"),
    path("mesas/abrir/", views_mesas.abrir_mesa, name="abrir_mesa"),
    path("mesas/<uuid:pk>/", views_mesas_detalle.vista_mesa_detalle, name="mesa_detalle"),
    path("mesas/<uuid:pk>/agregar/", views_mesas_detalle.agregar_item, name="mesa_agregar"),
    path("mesas/<uuid:pk>/quitar/", views_mesas_detalle.quitar_linea, name="mesa_quitar"),
    path("mesas/<uuid:pk>/repetir/", views_mesas_detalle.repetir_ultima_ronda, name="mesa_repetir"),
    path("mesas/<uuid:pk>/cancelar/", views_mesas_detalle.cancelar_mesa, name="mesa_cancelar"),
    path("mesas/<uuid:pk>/cobrar/", views_mesas_cobro.cobrar_mesa, name="mesa_cobrar"),
    path("mesas/<uuid:pk>/cobrar-parcial/", views_mesas_cobro.cobrar_parcial, name="mesa_cobrar_parcial"),
    path("productos/", views.vista_stock, name="stock"),
    path("productos/reponer/", views.vista_reponer_stock, name="reponer_stock"),
    path("productos/combo/nuevo/", views_combos.crear_combo, name="crear_combo"),
    path("productos/combo/<uuid:pk>/editar/", views_combos.editar_combo, name="editar_combo"),
    path("productos/ajustar/<uuid:producto_id>/", views.ajustar_stock, name="ajustar_stock"),
    path("productos/editar/<uuid:producto_id>/", views.editar_producto, name="editar_producto"),
    path("productos/baja/<uuid:producto_id>/", views.bajar_producto, name="bajar_producto"),
    path("productos/categoria/nueva/", views.crear_categoria, name="crear_categoria"),
    path("productos/exportar-excel/", views_excel.exportar_excel_stock, name="exportar_excel_stock"),
    path("productos/importar-excel/", views_excel.importar_excel_stock, name="importar_excel_stock"),
    path("ventas/", views_ventas.vista_ventas, name="ventas"),
    path("ventas/anular/<uuid:venta_id>/", views_ventas.anular_venta, name="anular_venta"),
    path("ventas/editar/<uuid:venta_id>/", views_ventas.editar_venta, name="editar_venta"),
    path("cierre/", views_turnos.vista_caja_turnos, name="cierre"),
    path("cierre/abrir/", views_turnos.abrir_turno, name="abrir_turno"),
    path("cierre/cerrar/", views_turnos.cerrar_turno, name="cerrar_turno"),
    path("cierre/detalle/<uuid:turno_id>/", views_turnos.detalle_turno, name="detalle_turno"),
    path("cierre/exportar-excel/<uuid:turno_id>/", views_excel.exportar_excel_turno, name="exportar_excel_turno"),
    path("cierre/movimiento/", views.registrar_movimiento_caja, name="registrar_movimiento_caja"),
    path("cierre/movimiento/eliminar/<uuid:mov_id>/", views.eliminar_movimiento_caja, name="eliminar_movimiento_caja"),
    path("cierre/guardar/", views.guardar_cierre_caja, name="guardar_cierre_caja"),
]
