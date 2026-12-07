import uuid
from decimal import Decimal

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
    es_combo = models.BooleanField(default=False, verbose_name="Es combo")
    fecha_vencimiento_combo = models.DateField(
        null=True, blank=True, verbose_name="Vencimiento del combo (opcional)"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["nombre"]

    def __str__(self):
        if self.codigo_barras:
            return f"{self.nombre} ({self.codigo_barras})"
        return self.nombre

    # ---- Combos / promociones (un combo no tiene stock propio: usa el de sus componentes) ----
    @property
    def combo_vencido(self):
        return bool(
            self.es_combo
            and self.fecha_vencimiento_combo
            and timezone.localdate() > self.fecha_vencimiento_combo
        )

    @property
    def stock_disponible(self):
        if not self.es_combo:
            return self.stock_actual
        if self.combo_vencido:
            return 0
        items = list(self.items_combo.all())
        if not items:
            return 0
        return max(0, min(item.producto.stock_actual // max(item.cantidad, 1) for item in items))

    @property
    def costo_calculado(self):
        if not self.es_combo:
            return self.precio_costo
        from decimal import Decimal

        return sum(
            ((item.producto.precio_costo or Decimal("0")) * item.cantidad for item in self.items_combo.all()),
            Decimal("0"),
        )

    @property
    def precio_individual_total(self):
        from decimal import Decimal

        return sum(
            ((item.producto.precio_venta or Decimal("0")) * item.cantidad for item in self.items_combo.all()),
            Decimal("0"),
        )


class ComboItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    combo = models.ForeignKey(Producto, on_delete=models.CASCADE, related_name="items_combo")
    producto = models.ForeignKey(Producto, on_delete=models.PROTECT, related_name="en_combos")
    cantidad = models.PositiveIntegerField(default=1)

    class Meta:
        unique_together = ("combo", "producto")

    def __str__(self):
        return f"{self.cantidad}x {self.producto.nombre} en {self.combo.nombre}"


class Venta(models.Model):
    METODOS_PAGO = [
        ("EFECTIVO", "Efectivo"),
        ("TRANSFERENCIA", "Transferencia"),
        ("DEBITO", "Débito"),
        ("CREDITO", "Crédito"),
        ("MIXTO", "Mixto (Efectivo + Transf.)"),
    ]
    ESTADOS = [
        ("COBRADA", "Cobrada"),
        ("ANULADA", "Anulada"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    fecha_hora = models.DateTimeField(auto_now_add=True)
    total = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    metodo_pago = models.CharField(max_length=20, choices=METODOS_PAGO, default="EFECTIVO")
    # Desglose exacto del cobro: efectivo + transferencia (o digital) == total
    monto_efectivo = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    monto_transferencia = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    estado = models.CharField(max_length=15, choices=ESTADOS, default="COBRADA")
    observacion = models.CharField(max_length=200, blank=True, default="")
    turno = models.ForeignKey(
        "kiosco.Turno",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ventas",
    )
    sincronizado = models.BooleanField(default=False)

    class Meta:
        ordering = ["-fecha_hora"]

    def __str__(self):
        return f"Venta {str(self.id)[:8]} - ${self.total}"

    def sincronizar_montos(self):
        """Pagos simples: efectivo => todo efectivo; cualquier otro medio => todo digital.
        En MIXTO los montos los define quien cobra (se validan en las vistas)."""
        if self.metodo_pago == "MIXTO":
            return
        total = Decimal(str(self.total or 0))
        if self.metodo_pago == "EFECTIVO":
            self.monto_efectivo, self.monto_transferencia = total, Decimal("0.00")
        else:
            self.monto_efectivo, self.monto_transferencia = Decimal("0.00"), total

    def save(self, *args, **kwargs):
        if self.metodo_pago != "MIXTO":
            self.sincronizar_montos()
            campos = kwargs.get("update_fields")
            if campos is not None:
                kwargs["update_fields"] = set(campos) | {"monto_efectivo", "monto_transferencia"}
        super().save(*args, **kwargs)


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
from .models_mesas import DetalleMesa, Mesa  # noqa: E402,F401