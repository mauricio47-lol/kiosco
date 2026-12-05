from decimal import Decimal, InvalidOperation


def parsear_montos_mixto(efectivo_raw, transferencia_raw, total):
    """Valida un pago mixto (efectivo + transferencia) contra el total de la venta.

    Devuelve (monto_efectivo, monto_transferencia) como Decimal con 2 decimales.
    Lanza ValueError si algun importe es invalido, si alguno es <= 0 o si la suma
    difiere del total en mas de $ 0,01.
    """

    def importe(raw, etiqueta):
        try:
            valor = Decimal(str(raw if raw is not None else "").strip().replace(",", "."))
            if not valor.is_finite():
                raise InvalidOperation
            return valor.quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            raise ValueError(f"Ingresá un importe válido de {etiqueta}.")

    efectivo = importe(efectivo_raw, "efectivo")
    transferencia = importe(transferencia_raw, "transferencia")
    if efectivo <= 0 or transferencia <= 0:
        raise ValueError("En un pago mixto, efectivo y transferencia deben ser mayores a 0.")
    total = Decimal(str(total))
    if abs((efectivo + transferencia) - total) > Decimal("0.01"):
        raise ValueError(
            f"Efectivo + transferencia ($ {efectivo + transferencia:.2f}) no coincide con el total ($ {total:.2f})."
        )
    return efectivo, transferencia
