from django import forms
from .models import Producto


class ProductoForm(forms.ModelForm):
    class Meta:
        model = Producto
        fields = [
            "nombre",
            "categoria",
            "precio_costo",
            "precio_venta",
            "stock_actual",
            "stock_minimo",
            "codigo_barras",
        ]
        widgets = {
            "nombre": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "Nombre del producto"}
            ),
            "categoria": forms.Select(
                attrs={"class": "form-select"}
            ),
            "precio_costo": forms.NumberInput(
                attrs={"class": "form-control", "step": "0.01", "min": "0"}
            ),
            "precio_venta": forms.NumberInput(
                attrs={"class": "form-control", "step": "0.01", "min": "0"}
            ),
            "stock_actual": forms.NumberInput(
                attrs={"class": "form-control", "min": "0"}
            ),
            "stock_minimo": forms.NumberInput(
                attrs={"class": "form-control", "min": "0"}
            ),
            "codigo_barras": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "Código de barras"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["categoria"].empty_label = "Sin categoría (General)"

    def clean_codigo_barras(self):
        codigo = self.cleaned_data["codigo_barras"].strip()
        if Producto.objects.filter(codigo_barras=codigo).exists():
            raise forms.ValidationError("Ya existe un producto con este código de barras.")
        return codigo

    def clean(self):
        cleaned_data = super().clean()
        costo = cleaned_data.get("precio_costo")
        venta = cleaned_data.get("precio_venta")

        if costo is not None and venta is not None and venta < costo:
            self.add_error(
                "precio_venta",
                "El precio de venta no puede ser menor al precio de costo."
            )
        return cleaned_data

    def clean_codigo_barras(self):
        codigo = self.cleaned_data["codigo_barras"].strip()
        qs = Producto.objects.filter(codigo_barras=codigo)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("Ya existe un producto con este código de barras.")
        return codigo


