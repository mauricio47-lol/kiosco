import uuid
from decimal import Decimal

from django.db import models
from django.db.models import Sum


class Mesa(models.Model):
    """Cuenta abierta: se van cargando consumos de a poco y se cobra al cierre (o en pagos parciales)."""

    ESTADOS = [
        ("ABIERTA", "Abierta"),
        ("CERRADA", "Cerrada"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    nombre = models.CharField(max_length=60)
    estado = models.CharField(max_length=15, choices=ESTADOS, default="ABIERTA")
    abierta_en = models.DateTimeField(auto_now_add=True)
    cerrada_en = models.DateTimeField(null=True, blank=True)
    observacion = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        ordering = ["abierta_en"]

    def __str__(self):
        return f"{self.nombre} ({self.get_estado_display()})"

    @property
    def total(self):
        """Suma de los subtotales de todas las líneas de la mesa."""
        return self.detalles.aggregate(t=Sum("subtotal"))["t"] or Decimal("0.00")

    @property
    def cantidad_items(self):
        """Suma de las cantidades de todas las líneas de la mesa."""
        return self.detalles.aggregate(c=Sum("cantidad"))["c"] or 0

    @property
    def ultima_ronda(self):
        """Última línea agregada (por hora de carga), o None si la mesa está vacía."""
        return self.detalles.select_related("producto").order_by("-agregado_en").first()


class DetalleMesa(models.Model):
    """Una línea = una ronda pedida a una hora exacta. Nunca se agrupan líneas de distintas horas."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    mesa = models.ForeignKey(Mesa, on_delete=models.CASCADE, related_name="detalles")
    producto = models.ForeignKey("kiosco.Producto", on_delete=models.PROTECT)
    cantidad = models.PositiveIntegerField(default=1)
    precio_unitario = models.DecimalField(max_digits=12, decimal_places=2)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2)
    # Combos: productos exactos consumidos y texto de la elección (ver DetalleVenta)
    opciones_combo_json = models.JSONField(default=list, blank=True)
    detalle_variante = models.CharField(max_length=250, blank=True, default="")
    agregado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["agregado_en"]

    def __str__(self):
        return f"{self.cantidad}x {self.producto.nombre} ({self.mesa.nombre})"
