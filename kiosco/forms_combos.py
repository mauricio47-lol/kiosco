from decimal import Decimal

from django import forms

from .models import Categoria, Producto


class ComboForm(forms.Form):
    nombre = forms.CharField(
        max_length=150,
        label="Nombre del combo",
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Ej: Fernet + Coca"}),
    )
    categoria = forms.ModelChoiceField(
        queryset=Categoria.objects.all(),
        required=False,
        empty_label="Sin categoría (General)",
        label="Categoría",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    codigo_barras = forms.CharField(
        max_length=50,
        required=False,
        label="Código de barras / corto",
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Opcional"}),
    )
    fecha_vencimiento_combo = forms.DateField(
        required=False,
        label="Válido hasta (opcional)",
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date", "class": "form-control"}),
    )
    precio_venta = forms.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0.01"),
        label="Precio del combo ($)",
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01", "min": "0.01"}),
    )
    activo = forms.BooleanField(
        required=False,
        initial=True,
        label="Activo",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    def __init__(self, *args, combo=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.combo = combo

    def clean_nombre(self):
        nombre = (self.cleaned_data.get("nombre") or "").strip()
        if not nombre:
            raise forms.ValidationError("Ingresá el nombre del combo.")
        return nombre

    def clean_codigo_barras(self):
        codigo = (self.cleaned_data.get("codigo_barras") or "").strip()
        if not codigo:
            return None
        qs = Producto.objects.filter(codigo_barras=codigo)
        if self.combo is not None:
            qs = qs.exclude(pk=self.combo.pk)
        if qs.exists():
            raise forms.ValidationError("Ya existe un producto o combo con este código.")
        return codigo
