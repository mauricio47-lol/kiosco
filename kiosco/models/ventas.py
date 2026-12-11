import uuid
from decimal import Decimal

from django.db import models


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
        """Pagos simples: efectivo => todo efectivo; cualquier otro medio => todo digital."""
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
    producto = models.ForeignKey("kiosco.Producto", on_delete=models.PROTECT)
    cantidad = models.PositiveIntegerField()
    precio_unitario = models.DecimalField(max_digits=10, decimal_places=2)
    subtotal = models.DecimalField(max_digits=10, decimal_places=2)
    opciones_combo_json = models.JSONField(default=list, blank=True)
    detalle_variante = models.CharField(max_length=250, blank=True, default="")

    def __str__(self):
        return f"{self.cantidad}x {self.producto.nombre}"
