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
    unidades_por_bulto = models.PositiveIntegerField(default=1, verbose_name="Unidades por caja/bulto")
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

    @property
    def combo_vencido(self):
        return bool(
            self.es_combo
            and self.fecha_vencimiento_combo
            and timezone.localdate() > self.fecha_vencimiento_combo
        )

    @property
    def stock_disponible(self):
        """Combos: por cada renglón se suman las existencias de sus opciones activas y se divide
        por la cantidad pedida; el combo disponible es el mínimo entre todos los renglones."""
        if not self.es_combo:
            return self.stock_actual
        if self.combo_vencido:
            return 0
        items = list(self.items_combo.all())
        if not items:
            return 0
        disponibles = [
            sum(max(p.stock_actual, 0) for p in item.opciones_lista(solo_activas=True))
            // max(item.cantidad, 1)
            for item in items
        ]
        return max(0, min(disponibles))

    @property
    def costo_calculado(self):
        """Costo del combo: por renglón, el mayor costo entre sus opciones x cantidad."""
        if not self.es_combo:
            return self.precio_costo
        total = Decimal("0")
        for item in self.items_combo.all():
            costos = [(o.precio_costo or Decimal("0")) for o in item.opciones_lista()]
            total += (max(costos) if costos else Decimal("0")) * item.cantidad
        return total

    @property
    def precio_individual_total(self):
        """Suma de precios por separado: por renglón, el mayor precio entre sus opciones x cantidad."""
        total = Decimal("0")
        for item in self.items_combo.all():
            precios = [(o.precio_venta or Decimal("0")) for o in item.opciones_lista()]
            total += (max(precios) if precios else Decimal("0")) * item.cantidad
        return total


class ComboItem(models.Model):
    """Renglón de un combo: `cantidad` unidades a elegir entre `productos_opciones`."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    combo = models.ForeignKey(Producto, on_delete=models.CASCADE, related_name="items_combo")
    producto = models.ForeignKey(
        Producto, on_delete=models.PROTECT, related_name="en_combos", null=True, blank=True
    )
    productos_opciones = models.ManyToManyField(Producto, related_name="en_items_combo", blank=True)
    etiqueta_grupo = models.CharField(max_length=80, blank=True, default="")
    cantidad = models.PositiveIntegerField(default=1)

    def opciones_lista(self, solo_activas=False):
        opciones = list(self.productos_opciones.all())
        if not opciones and self.producto_id:
            opciones = [self.producto]
        if solo_activas:
            opciones = [p for p in opciones if p.activo]
        return opciones

    @property
    def etiqueta_visible(self):
        if self.etiqueta_grupo:
            return self.etiqueta_grupo
        opciones = self.opciones_lista()
        if len(opciones) == 1:
            return opciones[0].nombre
        return f"{len(opciones)} opciones"

    @property
    def resumen(self):
        n = len(self.opciones_lista())
        if n > 1 and self.etiqueta_grupo:
            return f"{self.cantidad}x {self.etiqueta_grupo} ({n} opciones)"
        return f"{self.cantidad}x {self.etiqueta_visible}"

    def __str__(self):
        return f"{self.cantidad}x {self.etiqueta_visible} en {self.combo.nombre}"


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
