import uuid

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

    # Se completan al cerrar el turno (foto de lo que dijo el sistema y lo que se contó)
    efectivo_esperado = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    transferencias_esperadas = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    efectivo_contado = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    transferencias_contadas = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    diferencia = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    ganancia = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    observaciones = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-abierto_en"]

    @property
    def total_esperado(self):
        return self.efectivo_esperado + self.transferencias_esperadas

    @property
    def total_contado(self):
        return self.efectivo_contado + self.transferencias_contadas

    def __str__(self):
        return f"{self.get_nombre_display()} ({self.get_estado_display()}) {self.abierto_en:%d/%m/%Y %H:%M}"
