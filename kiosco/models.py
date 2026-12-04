import uuid
from django.db import models
from django.utils import timezone

class Categoria(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    nombre = models.CharField(max_length=100, unique=True)

    class Meta:
        verbose_name = "Categoría"
        verbose_name_plural = "Categorías"
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class Producto(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    codigo_barras = models.CharField(max_length=50, unique=True, db_index=True, blank=True, null=True)
    nombre = models.CharField(max_length=150)
    categoria = models.ForeignKey(
        Categoria,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="productos",
    )
    precio_costo = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    precio_venta = models.DecimalField(max_digits=10, decimal_places=2)
    stock_actual = models.IntegerField(default=0)
    stock_minimo = models.IntegerField(default=5)
    unidades_por_bulto = models.PositiveIntegerField(default=1, verbose_name='Unidades por caja/bulto')
    activo = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["nombre"]

    def __str__(self):
        if self.codigo_barras:
            return f"{self.nombre} ({self.codigo_barras})"
        return self.nombre


class Venta(models.Model):
    METODOS_PAGO = [
        ("EFECTIVO", "Efectivo"),
        ("TRANSFERENCIA", "Transferencia"),
        ("DEBITO", "Débito"),
        ("CREDITO", "Crédito"),
    ]
    ESTADOS = [
        ("COBRADA", "Cobrada"),
        ("ANULADA", "Anulada"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    fecha_hora = models.DateTimeField(auto_now_add=True)
    total = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    metodo_pago = models.CharField(max_length=20, choices=METODOS_PAGO, default="EFECTIVO")
    estado = models.CharField(max_length=15, choices=ESTADOS, default="COBRADA")
    sincronizado = models.BooleanField(default=False)

    class Meta:
        ordering = ["-fecha_hora"]

    def __str__(self):
        return f"Venta {str(self.id)[:8]} - ${self.total}"


class DetalleVenta(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    venta = models.ForeignKey(Venta, on_delete=models.CASCADE, related_name="detalles")
    producto = models.ForeignKey(Producto, on_delete=models.PROTECT)
    cantidad = models.PositiveIntegerField()
    precio_unitario = models.DecimalField(max_digits=10, decimal_places=2)
    subtotal = models.DecimalField(max_digits=10, decimal_places=2)

    def __str__(self):
        return f"{self.cantidad}x {self.producto.nombre}"


class MovimientoStock(models.Model):
    TIPOS = [
        ("VENTA", "Venta en mostrador"),
        ("INGRESO", "Ingreso de proveedor"),
        ("AJUSTE", "Ajuste manual / Merma"),
        ("ANULACION", "Anulación de venta"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    producto = models.ForeignKey(
        Producto, on_delete=models.PROTECT, related_name="movimientos"
    )
    tipo = models.CharField(max_length=15, choices=TIPOS)
    cantidad_delta = models.IntegerField()
    observacion = models.CharField(max_length=200, blank=True)
    fecha_hora = models.DateTimeField(auto_now_add=True)
    sincronizado = models.BooleanField(default=False)

    class Meta:
        ordering = ["-fecha_hora"]

    def __str__(self):
        signo = "+" if self.cantidad_delta > 0 else ""
        return f"{self.producto.nombre}: {signo}{self.cantidad_delta} ({self.tipo})"
    



class MovimientoCaja(models.Model):
    TIPOS_MOVIMIENTO = [
        ("INGRESO", "Ingreso / Cambio inicial"),
        ("EGRESO", "Egreso / Pago a proveedor"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    fecha_hora = models.DateTimeField(default=timezone.now)
    tipo = models.CharField(max_length=10, choices=TIPOS_MOVIMIENTO)
    concepto = models.CharField(max_length=150)
    monto = models.DecimalField(max_digits=10, decimal_places=2)
    sincronizado = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.get_tipo_display()} - ${self.monto} ({self.concepto})"


class CierreCaja(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    fecha_cierre = models.DateField()
    fecha_hora_registro = models.DateTimeField(auto_now_add=True)
    total_efectivo_sistema = models.DecimalField(max_digits=10, decimal_places=2)
    total_transferencia = models.DecimalField(max_digits=10, decimal_places=2)
    total_debito = models.DecimalField(max_digits=10, decimal_places=2)
    total_credito = models.DecimalField(max_digits=10, decimal_places=2)
    total_ingresos_caja = models.DecimalField(max_digits=10, decimal_places=2)
    total_egresos_caja = models.DecimalField(max_digits=10, decimal_places=2)
    efectivo_esperado = models.DecimalField(max_digits=10, decimal_places=2)
    efectivo_real = models.DecimalField(max_digits=10, decimal_places=2)
    diferencia = models.DecimalField(max_digits=10, decimal_places=2)
    observaciones = models.CharField(max_length=255, blank=True)
    sincronizado = models.BooleanField(default=False)

    def __str__(self):
        return f"Cierre {self.fecha_cierre} (Dif: ${self.diferencia})"


# Modelo de turnos (definido en su propio archivo para no mezclarlo con lo anterior)
from .models_turnos import Turno  # noqa: E402,F401