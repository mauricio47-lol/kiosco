"""Respaldo, exportación e importación del catálogo de productos en Excel.

Variables de entorno (si están vacías, la escritura automática se omite):
    RUTA_EXCEL_CATALOGO  ruta completa del .xlsx de respaldo
    SUCURSAL_NOMBRE      nombre de sucursal (default "El Garage")
"""
import io
import logging
import os
import threading
from decimal import Decimal, InvalidOperation

from django.db import connections, transaction
from django.utils import timezone
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

logger = logging.getLogger(__name__)

HOJA_PRODUCTOS = "Productos"
HOJA_INFO = "Información"
ENCABEZADOS = [
    "Producto", "Variante", "Código SKU", "Código producto base", "Proveedor",
    "Sucursal", "Stock", "Unidad", "Controla stock", "Precio costo",
    "Precio público", "Costo heredado", "Precio heredado",
]
ANCHOS = dict(zip("ABCDEFGHIJKLM", [34, 28, 20, 24, 24, 22, 14, 12, 16, 16, 16, 16, 17]))
FMT_TEXTO, FMT_NUM = "@", "#,##0.00"
_FILL_HEAD = PatternFill("solid", fgColor="FF4472C4")
_FILL_ALT = PatternFill("solid", fgColor="FFF4F7FB")
_FONT_HEAD = Font(name="Calibri", size=11, bold=True, color="FFFFFFFF")
_FONT_BODY = Font(name="Calibri", size=11)

_lock_escritura = threading.Lock()
_timer = None
_timer_lock = threading.Lock()


class FormatoInvalido(Exception):
    """El archivo no corresponde al formato exportado por el sistema."""


def sucursal_nombre():
    return os.getenv("SUCURSAL_NOMBRE") or "El Garage"


def ruta_catalogo():
    return (os.getenv("RUTA_EXCEL_CATALOGO") or "").strip()


# ---------------------------------------------------------------- construcción
def construir_workbook(productos):
    """Arma el libro a partir de un iterable de productos ya ordenados."""
    productos = list(productos)
    sucursal = sucursal_nombre()
    wb = Workbook()
    ws = wb.active
    ws.title = HOJA_PRODUCTOS

    for col, titulo in enumerate(ENCABEZADOS, start=1):
        c = ws.cell(row=1, column=col, value=titulo)
        c.font, c.fill = _FONT_HEAD, _FILL_HEAD
        if col in (3, 4):
            c.number_format = FMT_TEXTO
        elif col in (7, 10, 11):
            c.number_format = FMT_NUM

    for i, p in enumerate(productos):
        r = i + 2
        codigo = p.codigo_barras or ""
        valores = [
            p.nombre, "", codigo, codigo, "Sin proveedor", sucursal,
            float(p.stock_actual), "Unidad", "Sí",
            float(p.precio_costo), float(p.precio_venta), "No", "No",
        ]
        for col, v in enumerate(valores, start=1):
            c = ws.cell(row=r, column=col, value=v)
            c.font = _FONT_BODY
            if col in (3, 4):
                c.number_format = FMT_TEXTO
            elif col in (7, 10, 11):
                c.number_format = FMT_NUM
            if r >= 3 and r % 2 == 1:
                c.fill = _FILL_ALT

    for letra, ancho in ANCHOS.items():
        ws.column_dimensions[letra].width = ancho
    ws.freeze_panes = "A2"
    ultima = max(len(productos) + 1, 1)
    ws.auto_filter.ref = f"A1:M{ultima}"

    info = wb.create_sheet(HOJA_INFO)
    ahora = timezone.localtime() if timezone.is_aware(timezone.now()) else timezone.now()
    filas = [
        ("Generado el", ahora.strftime("%d/%m/%Y, %H:%M:%S")),
        ("Filas exportadas", len(productos)),
        ("Alcance", f"Sucursal: {sucursal}"),
        ("Aviso", "Copia de respaldo generada automáticamente por Gestor Kiosco."),
        ("Buscador", "Usá las flechas de filtro de la fila azul; cada una permite buscar y combinar condiciones."),
    ]
    for r, (k, v) in enumerate(filas, start=1):
        a, b = info.cell(row=r, column=1, value=k), info.cell(row=r, column=2, value=v)
        a.font = b.font = Font(name="Calibri", size=11, bold=(r == 1))
    info.column_dimensions["A"].width = 24
    info.column_dimensions["B"].width = 92
    return wb


def _productos_activos():
    from .models import Producto
    return Producto.objects.filter(activo=True).order_by("nombre")


def workbook_catalogo():
    return construir_workbook(_productos_activos())


def exportar_bytes():
    buf = io.BytesIO()
    workbook_catalogo().save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------- escritura
def guardar_atomico(wb, ruta):
    """Guarda en ~tmp_<nombre> y reemplaza. Devuelve False si el archivo está
    abierto en Excel (PermissionError) o la carpeta no está disponible."""
    carpeta, nombre = os.path.split(ruta)
    tmp = os.path.join(carpeta, f"~tmp_{nombre}")
    try:
        with _lock_escritura:
            wb.save(tmp)
            os.replace(tmp, ruta)
        return True
    except PermissionError:
        logger.warning("No se pudo escribir %s: archivo abierto en Excel.", ruta)
    except OSError as exc:
        logger.warning("No se pudo escribir %s: %s", ruta, exc)
    try:
        if os.path.exists(tmp):
            os.remove(tmp)
    except OSError:
        pass
    return False


def actualizar_catalogo_sync():
    """Regenera el respaldo. True=escrito, False=falló, None=sin ruta configurada."""
    ruta = ruta_catalogo()
    if not ruta:
        return None
    try:
        return guardar_atomico(workbook_catalogo(), ruta)
    except Exception:  # nunca romper una operación por el respaldo
        logger.exception("Error generando respaldo de catálogo")
        return False


def _tarea_diferida():
    try:
        actualizar_catalogo_sync()
    finally:
        connections.close_all()


def programar_actualizacion_catalogo(retraso=0.5):
    """Debounce de ~0.5 s, disparado recién cuando la transacción hace commit."""
    if not ruta_catalogo():
        return

    def _lanzar():
        global _timer
        with _timer_lock:
            if _timer is not None:
                _timer.cancel()
            _timer = threading.Timer(retraso, _tarea_diferida)
            _timer.daemon = True
            _timer.start()

    transaction.on_commit(_lanzar)


# ------------------------------------------------------------------ importación
def leer_filas(archivo):
    """Valida el formato estricto y devuelve las filas (sin tocar la BD)."""
    nombre = getattr(archivo, "name", "") or ""
    if not nombre.lower().endswith(".xlsx"):
        raise FormatoInvalido("El archivo debe ser .xlsx.")
    try:
        wb = load_workbook(archivo, data_only=True, read_only=True)
    except Exception as exc:
        raise FormatoInvalido("No se pudo leer el archivo como Excel (.xlsx).") from exc
    if HOJA_PRODUCTOS not in wb.sheetnames:
        raise FormatoInvalido(f"Falta la pestaña «{HOJA_PRODUCTOS}».")
    ws = wb[HOJA_PRODUCTOS]
    filas = ws.iter_rows(values_only=True)
    cab = next(filas, None) or ()
    cab = [("" if v is None else str(v).strip()) for v in cab][: len(ENCABEZADOS)]
    if cab != ENCABEZADOS:
        raise FormatoInvalido("Los encabezados no coinciden con los del archivo exportado.")
    return [f for f in filas if f and any(v not in (None, "") for v in f)]


def _dec(valor, default="0"):
    if valor in (None, ""):
        return Decimal(default)
    try:
        return Decimal(str(valor).replace(",", ".")).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return Decimal(default)


def _entero(valor):
    """Stock del sistema es entero y no negativo."""
    return max(int(_dec(valor).to_integral_value()), 0)


def _texto(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


@transaction.atomic
def importar_filas(filas):
    """Crea/actualiza productos. Devuelve (creados, actualizados, omitidos)."""
    from .models import MovimientoStock, Producto

    creados = actualizados = omitidos = 0
    for f in filas:
        f = list(f) + [None] * (len(ENCABEZADOS) - len(f))
        nombre = _texto(f[0])[:150]
        precio = _dec(f[10])
        if not nombre:
            omitidos += 1
            continue
        codigo = (_texto(f[2]) or _texto(f[3]))[:50] or None
        stock, costo = _entero(f[6]), _dec(f[9])

        prod = None
        if codigo:
            prod = Producto.objects.filter(codigo_barras=codigo).first()
        if prod is None:
            prod = Producto.objects.filter(nombre__iexact=nombre).first()

        if prod:
            anterior = prod.stock_actual
            prod.nombre, prod.codigo_barras = nombre, codigo
            prod.precio_costo, prod.precio_venta = costo, precio
            prod.stock_actual, prod.activo = stock, True
            prod.save()
            if anterior != stock:
                MovimientoStock.objects.create(
                    producto=prod, tipo="AJUSTE", cantidad_delta=stock - anterior,
                    observacion="Importación desde Excel",
                )
            actualizados += 1
        else:
            prod = Producto.objects.create(
                nombre=nombre, codigo_barras=codigo, precio_costo=costo,
                precio_venta=precio, stock_actual=stock, activo=True,
            )
            if stock > 0:
                MovimientoStock.objects.create(
                    producto=prod, tipo="INGRESO", cantidad_delta=stock,
                    observacion="Importación desde Excel",
                )
            creados += 1
    return creados, actualizados, omitidos
