import uuid
from decimal import Decimal

from django.db import models
from django.utils import timezone


class Turno(models.Model):
    NOMBRES = [
        ("MANANA", "Mañana"),
        ("TARDE", "Tarde"),
        ("NOCHE", "Noche"),
    ]
    ESTADOS = [
        ("ABIERTO", "Abierto"),
        ("CERRADO", "Cerrado"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    nombre = models.CharField(max_length=10, choices=NOMBRES, default="MANANA")
    estado = models.CharField(max_length=10, choices=ESTADOS, default="ABIERTO")
    abierto_en = models.DateTimeField(default=timezone.now)
    cerrado_en = models.DateTimeField(null=True, blank=True)
    efectivo_inicial = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    efectivo_esperado = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    transferencias_esperadas = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    efectivo_contado = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    transferencias_contadas = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    efectivo_retirado = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    diferencia = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    ganancia = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    observaciones = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-abierto_en"]

    @property
    def total_esperado(self):
        return self.efectivo_esperado

    @property
    def total_contado(self):
        return self.efectivo_contado

    @property
    def efectivo_en_caja_cierre(self):
        return max(self.efectivo_contado, Decimal("0.00"))

    def __str__(self):
        return f"{self.get_nombre_display()} ({self.get_estado_display()}) {self.abierto_en:%d/%m/%Y %H:%M}"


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
