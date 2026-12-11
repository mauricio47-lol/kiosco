"""Respaldo, exportación e importación del catálogo de productos en Excel.

Variables de entorno (si están vacías, la escritura automática se omite):
    RUTA_CARPETA_DRIVE   carpeta principal (p. ej. G:\Mi unidad\Kiosco). El sistema crea
                         Respaldos/ (cola rotativa Catalogo_Kiosco_1/2/3.xlsx) y Cajas/.
    RUTA_EXCEL_CATALOGO  (compatibilidad) si no hay RUTA_CARPETA_DRIVE, Respaldos/ se crea
                         junto a este archivo.
    RUTA_EXCEL_CAJA      (compatibilidad) si no hay RUTA_CARPETA_DRIVE, Cajas/ se crea
                         junto a este archivo.
    SUCURSAL_NOMBRE      nombre de sucursal (default "El Garage")
"""
import io
import logging
import os
import threading
from decimal import Decimal, InvalidOperation
from pathlib import Path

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
    "Precio público", "Costo heredado", "Precio heredado", "Categoría",
]
ANCHOS = dict(zip("ABCDEFGHIJKLMN", [34, 28, 20, 24, 24, 22, 14, 12, 16, 16, 16, 16, 17, 22]))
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


NOMBRE_CATALOGO = "Catalogo_Kiosco.xlsx"


def _env(nombre):
    return (os.getenv(nombre) or "").strip()


def carpeta_drive():
    v = _env("RUTA_CARPETA_DRIVE")
    return Path(v) if v else None


def carpeta_respaldos():
    """<RUTA_CARPETA_DRIVE>/Respaldos o, si no está definida, <carpeta de RUTA_EXCEL_CATALOGO>/Respaldos.
    None si no hay ninguna ruta configurada."""
    base = carpeta_drive()
    if base:
        return base / "Respaldos"
    cat = _env("RUTA_EXCEL_CATALOGO")
    return Path(cat).parent / "Respaldos" if cat else None


def carpeta_cajas():
    """<RUTA_CARPETA_DRIVE>/Cajas o, si no está definida, <carpeta de RUTA_EXCEL_CAJA>/Cajas.
    None si no hay ninguna ruta configurada."""
    base = carpeta_drive()
    if base:
        return base / "Cajas"
    caja = _env("RUTA_EXCEL_CAJA")
    return Path(caja).parent / "Cajas" if caja else None


def ruta_catalogo():
    """Ruta base (sin número) dentro de Respaldos/; '' si no hay nada configurado.
    La cola rotativa usa <nombre>_1, _2 y _3 en esa misma carpeta."""
    carpeta = carpeta_respaldos()
    if not carpeta:
        return ""
    cat = _env("RUTA_EXCEL_CATALOGO")
    nombre = Path(cat).name if (cat and not carpeta_drive()) else NOMBRE_CATALOGO
    return str(carpeta / nombre)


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
        categoria = p.categoria.nombre if p.categoria else ""
        valores = [
            p.nombre, "", codigo, codigo, "Sin proveedor", sucursal,
            float(p.stock_actual), "Unidad", "Sí",
            float(p.precio_costo), float(p.precio_venta), "No", "No", categoria,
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
    ws.auto_filter.ref = f"A1:N{ultima}"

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
    # Solo productos fisicos: los combos no van al respaldo de 14 columnas (al reimportar
    # se pisarian o duplicarian como productos simples).
    return Producto.objects.filter(activo=True, es_combo=False).select_related("categoria").order_by("nombre")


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


N_RESPALDOS = 3


def rutas_respaldo(ruta):
    """Rutas de la cola rotativa: <nombre>_1.xlsx, <nombre>_2.xlsx y <nombre>_3.xlsx."""
    ruta = Path(ruta)
    return [ruta.with_name(f"{ruta.stem}_{n}{ruta.suffix}") for n in range(1, N_RESPALDOS + 1)]


def _mtime(p):
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def orden_de_escritura(rutas):
    """Orden en que se intentará escribir.

    1) los archivos que todavía no existen, en orden (_1, _2, _3);
    2) los existentes, del más antiguo al más reciente según su fecha de modificación
       en disco (así el orden persiste aunque se apague o reinicie la PC).
    """
    faltantes = [p for p in rutas if not p.exists()]
    existentes = sorted((p for p in rutas if p.exists()), key=_mtime)  # sorted es estable
    return faltantes + existentes


def guardar_rotativo(wb, ruta):
    """Guarda el libro en la cola rotativa de 3 archivos (FIFO).

    Escribe una sola vez en ~tmp_<nombre> y lo mueve con os.replace sobre el destino que
    toca. Si ese archivo está abierto/bloqueado (PermissionError) prueba con el siguiente
    más viejo; recién si ninguno se puede reemplazar descarta el temporal.
    Devuelve True si quedó escrito, False si no (sin interrumpir la operación).
    """
    base = Path(ruta)
    tmp = base.with_name(f"~tmp_{base.name}")
    try:
        base.parent.mkdir(parents=True, exist_ok=True)
        with _lock_escritura:
            wb.save(tmp)
            for destino in orden_de_escritura(rutas_respaldo(base)):
                try:
                    os.replace(tmp, destino)
                    return True
                except PermissionError:
                    logger.warning("No se pudo escribir %s: archivo abierto en Excel. "
                                   "Se prueba con el siguiente más viejo.", destino)
    except OSError as exc:
        logger.warning("No se pudo escribir el respaldo de catálogo en %s: %s", base.parent, exc)
    try:
        if tmp.exists():
            tmp.unlink()
    except OSError:
        pass
    return False


def actualizar_catalogo_sync():
    """Regenera el respaldo. True=escrito, False=falló, None=sin ruta configurada."""
    ruta = ruta_catalogo()
    if not ruta:
        return None
    try:
        return guardar_rotativo(workbook_catalogo(), ruta)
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
    if cab not in (ENCABEZADOS, ENCABEZADOS[:-1]):
        raise FormatoInvalido("Los encabezados no coinciden con los del archivo exportado.")
    n_cols = len(cab)
    resultado = []
    for f in filas:
        if f and any(v not in (None, "") for v in f):
            fila = list(f)[:n_cols] + [None] * max(0, n_cols - len(f))
            resultado.append(fila)
    return resultado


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
    from .models import Categoria, MovimientoStock, Producto

    categorias_cache = {c.nombre.lower(): c for c in Categoria.objects.all()}
    creados = actualizados = omitidos = 0
    for f in filas:
        tiene_col_categoria = len(f) >= len(ENCABEZADOS)
        f = list(f) + [None] * (len(ENCABEZADOS) - len(f))
        nombre = _texto(f[0])[:150]
        precio = _dec(f[10])
        if not nombre:
            omitidos += 1
            continue
        codigo = (_texto(f[2]) or _texto(f[3]))[:50] or None
        stock, costo = _entero(f[6]), _dec(f[9])

        categoria_obj = None
        if tiene_col_categoria:
            cat_nombre = _texto(f[13])[:100]
            if cat_nombre:
                clave = cat_nombre.lower()
                categoria_obj = categorias_cache.get(clave)
                if categoria_obj is None:
                    categoria_obj = Categoria.objects.create(nombre=cat_nombre)
                    categorias_cache[clave] = categoria_obj

        prod = None
        if codigo:
            prod = Producto.objects.filter(codigo_barras=codigo).first()
        if prod is None:
            prod = Producto.objects.filter(nombre__iexact=nombre).first()

        if prod is not None and prod.es_combo:
            # Los combos no forman parte del respaldo: no se pisan al reimportar
            omitidos += 1
            continue

        if prod:
            anterior = prod.stock_actual
            prod.nombre, prod.codigo_barras = nombre, codigo
            prod.precio_costo, prod.precio_venta = costo, precio
            prod.stock_actual, prod.activo = stock, True
            if tiene_col_categoria:
                prod.categoria = categoria_obj
            prod.save()
            if anterior != stock:
                MovimientoStock.objects.create(
                    producto=prod, tipo="AJUSTE", cantidad_delta=stock - anterior,
                    observacion="Importación desde Excel",
                )
            actualizados += 1
        else:
            prod = Producto.objects.create(
                nombre=nombre, codigo_barras=codigo, categoria=categoria_obj,
                precio_costo=costo, precio_venta=precio, stock_actual=stock, activo=True,
            )
            if stock > 0:
                MovimientoStock.objects.create(
                    producto=prod, tipo="INGRESO", cantidad_delta=stock,
                    observacion="Importación desde Excel",
                )
            creados += 1
    return creados, actualizados, omitidos