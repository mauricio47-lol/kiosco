import uuid
from django.db import models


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
    codigo_barras = models.CharField(max_length=50, unique=True, db_index=True)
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
    activo = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["nombre"]

    def __str__(self):
        return f"{self.nombre} ({self.codigo_barras})"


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