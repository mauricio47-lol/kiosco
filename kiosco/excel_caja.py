"""Control de caja automático por turno (una pestaña por turno).

Un libro por mes en <carpeta>/Cajas/: 'CONTROL DE CAJA - DICIEMBRE 2026.xlsx'.
La carpeta sale de RUTA_CARPETA_DRIVE o, por compatibilidad, de la carpeta de
RUTA_EXCEL_CAJA (si no hay nada configurado, la escritura se omite silenciosamente).
"""
import io
from copy import copy
import logging
import os
import threading
import unicodedata
from decimal import Decimal

from django.db import connections, transaction
from django.utils import timezone
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from pathlib import Path

from .excel_catalogo import carpeta_cajas, guardar_atomico

logger = logging.getLogger(__name__)

DIAS = ["LUNES", "MARTES", "MIÉRCOLES", "JUEVES", "VIERNES", "SÁBADO", "DOMINGO"]
TURNOS = {"M": "MAÑANA", "T": "TARDE", "N": "NOCHE"}
MEDIOS = {"EFECTIVO": "EFECTIVO", "TRANSFERENCIA": "TRANSFERENCIA",
          "DEBITO": "DÉBITO", "CREDITO": "CRÉDITO"}
FMT_MONEDA = "$#,##0.00"

_FINO = Side(style="thin", color="FF000000")
BORDE = Border(left=_FINO, right=_FINO, top=_FINO, bottom=_FINO)
GRIS = PatternFill("solid", fgColor="FFD9D9D9")
AMARILLO = PatternFill("solid", fgColor="FFFFF2CC")
CELESTE = PatternFill("solid", fgColor="FFBDD7EE")
FILL_EFECTIVO = PatternFill("solid", fgColor="FFE2EFDA")
FILL_DIGITAL = PatternFill("solid", fgColor="FFFFF2CC")
CENTRO = Alignment(horizontal="center", vertical="center")

FILA_ENCABEZADO = 5
PRIMERA_FILA = 6

# Zona libre para anotaciones manuales del usuario: columna P en adelante, filas 5 a 200.
# El sistema solo gestiona las columnas A a N.
COL_MANUAL_DESDE = 16
FILA_MANUAL_DESDE = 5
FILA_MANUAL_HASTA = 200

_lock_caja = threading.RLock()  # serializa leer-modificar-guardar del libro
_timers = {}
_timers_lock = threading.Lock()


MESES = {1: "ENERO", 2: "FEBRERO", 3: "MARZO", 4: "ABRIL", 5: "MAYO", 6: "JUNIO",
         7: "JULIO", 8: "AGOSTO", 9: "SEPTIEMBRE", 10: "OCTUBRE", 11: "NOVIEMBRE", 12: "DICIEMBRE"}


def ruta_caja():
    """Carpeta Cajas/ (texto) o '' si no hay nada configurado; sirve de interruptor."""
    c = carpeta_cajas()
    return str(c) if c else ""


def nombre_libro(turno):
    """'CONTROL DE CAJA - DICIEMBRE 2026.xlsx' según la fecha local de apertura del turno."""
    ap = timezone.localtime(turno.abierto_en) if timezone.is_aware(turno.abierto_en) else turno.abierto_en
    return f"CONTROL DE CAJA - {MESES[ap.month]} {ap.year}.xlsx"


def ruta_libro(turno):
    return Path(ruta_caja()) / nombre_libro(turno)


# ------------------------------------------------------------------ utilidades
def _sin_tildes(s):
    return "".join(c for c in unicodedata.normalize("NFD", str(s)) if unicodedata.category(c) != "Mn")


def inicial_turno(turno):
    """Devuelve 'M', 'T' o 'N' a partir de Turno.nombre (MANANA / TARDE / NOCHE)."""
    v = _sin_tildes(getattr(turno, "nombre", "") or "").strip().upper()[:1]
    return v if v in TURNOS else "M"


def nombre_turno(turno):
    return TURNOS[inicial_turno(turno)]


def _local(dt):
    return timezone.localtime(dt) if timezone.is_aware(dt) else dt


def _fmt_cant(c):
    c = Decimal(str(c))
    return str(int(c)) if c == c.to_integral_value() else str(c.normalize())


def nombre_hoja(turno, todos_los_turnos=()):
    """'03-12-26 M'; si hay otro turno igual el mismo día, sufijo (2), (3)..."""
    ini = inicial_turno(turno)
    fecha = _local(turno.abierto_en).strftime("%d-%m-%y")
    base = f"{fecha} {ini}"
    iguales = sorted(
        (t for t in todos_los_turnos
         if inicial_turno(t) == ini and _local(t.abierto_en).strftime("%d-%m-%y") == fecha),
        key=lambda t: (t.abierto_en, str(getattr(t, "pk", ""))),
    )
    pks = [getattr(t, "pk", None) for t in iguales]
    if getattr(turno, "pk", None) in pks:
        idx = pks.index(turno.pk)
        return base if idx == 0 else f"{base} ({idx + 1})"
    return base


def titulo_turno(turno):
    ap = _local(turno.abierto_en)
    return f"Control de Venta {DIAS[ap.weekday()]} {ap.strftime('%d/%m/%y')} {nombre_turno(turno)}"


# ------------------------------------------------------------------ construcción
def escribir_hoja(ws, turno, ventas):
    """Dibuja la hoja. `ventas`: lista de dicts
    {'total': Decimal, 'metodo_pago': str, 'items': [(nombre, cantidad), ...]}."""
    ws.merge_cells("A3:G3")
    ws["A3"] = titulo_turno(turno)
    ws["A3"].font = Font(name="Calibri", size=12, bold=True)
    ws["A3"].alignment = CENTRO

    for col, t in zip("ABCDEFG", ["N°", "HORA", "PRODUCTO", "PAGO EFECTIVO", "PAGO TRANSFERENCIA", "TOTAL", "MEDIO DE PAGO"]):
        c = ws[f"{col}{FILA_ENCABEZADO}"]
        c.value, c.fill, c.border, c.alignment = t, GRIS, BORDE, CENTRO
        c.font = Font(name="Calibri", size=11, bold=True)

    for i, v in enumerate(ventas):
        r = PRIMERA_FILA + i
        total = float(v["total"])
        efectivo = v["metodo_pago"] == "EFECTIVO"
        if "monto_efectivo" in v:
            m_ef, m_tr = float(v["monto_efectivo"]), float(v["monto_transferencia"])
        else:  # compatibilidad: ventas armadas sin desglose
            m_ef, m_tr = (total, 0.0) if efectivo else (0.0, total)
        lineas = [f"-{n} x{_fmt_cant(q)}" for n, q in v["items"]]
        ws[f"A{r}"] = i + 1
        ws[f"B{r}"] = v.get("hora", "")
        ws[f"C{r}"] = "\n".join(lineas)
        ws[f"D{r}"] = m_ef if m_ef > 0 else None
        ws[f"E{r}"] = m_tr if m_tr > 0 else None
        ws[f"F{r}"] = total
        ws[f"G{r}"] = (
            "Mixto" if v["metodo_pago"] == "MIXTO"
            else MEDIOS.get(v["metodo_pago"], str(v["metodo_pago"]).upper())
        )
        for col in "ABCDEFG":
            c = ws[f"{col}{r}"]
            c.border = BORDE
            c.font = Font(name="Calibri", size=11)
            c.alignment = CENTRO
        ws[f"C{r}"].alignment = Alignment(wrap_text=True, vertical="center", horizontal="left")
        for col in "DEF":
            ws[f"{col}{r}"].number_format = FMT_MONEDA
        ws[f"G{r}"].fill = FILL_EFECTIVO if efectivo else FILL_DIGITAL
        ws.row_dimensions[r].height = max(15, 15 * max(len(lineas), 1))

    ultima = max(PRIMERA_FILA, PRIMERA_FILA + len(ventas) - 1)
    resumen = [("I", "J", "TOTAL CAJA", f"=SUM(F{PRIMERA_FILA}:F{ultima})", AMARILLO),
               ("K", "L", "EFECTIVO", f"=SUM(D{PRIMERA_FILA}:D{ultima})", CELESTE),
               ("M", "N", "TRANSFERENCIA", f"=SUM(E{PRIMERA_FILA}:E{ultima})", CELESTE)]
    for a, b, titulo, formula, fill in resumen:
        ws.merge_cells(f"{a}5:{b}5")
        ws.merge_cells(f"{a}6:{b}6")
        ws[f"{a}5"] = titulo
        ws[f"{a}6"] = formula
        ws[f"{a}6"].number_format = FMT_MONEDA
        for col in (a, b):
            for fila, f in ((5, GRIS), (6, fill)):
                c = ws[f"{col}{fila}"]
                c.border, c.fill, c.alignment = BORDE, f, CENTRO
        ws[f"{a}5"].font = Font(name="Calibri", size=11, bold=True)

    for col, w in zip("ABCDEFGHIJKLMN", [7, 10, 40, 20, 22, 16, 20, 4, 14, 14, 14, 14, 14, 14]):
        ws.column_dimensions[col].width = w
    return ultima


def _leer_zona_manual(ws):
    """Guarda lo que el usuario escribió a la derecha de la tabla del sistema
    (columna P en adelante, filas 5 a 200): valores, estilos, celdas combinadas y anchos."""
    zona = {"celdas": [], "merges": [], "anchos": {}}
    if ws is None:
        return zona
    for (fila, col), c in list(ws._cells.items()):
        if col < COL_MANUAL_DESDE or not (FILA_MANUAL_DESDE <= fila <= FILA_MANUAL_HASTA):
            continue
        if c.value is not None or c.has_style:
            zona["celdas"].append((fila, col, c.value, copy(c._style)))
    for rng in ws.merged_cells.ranges:
        if (rng.min_col >= COL_MANUAL_DESDE and rng.min_row >= FILA_MANUAL_DESDE
                and rng.max_row <= FILA_MANUAL_HASTA):
            zona["merges"].append(rng.coord)
    for letra, dim in ws.column_dimensions.items():
        if dim.min and dim.min >= COL_MANUAL_DESDE and dim.width:
            zona["anchos"][letra] = dim.width
    return zona


def _restaurar_zona_manual(ws, zona):
    for fila, col, valor, estilo in zona["celdas"]:
        c = ws.cell(row=fila, column=col)
        c.value = valor
        c._style = copy(estilo)
    for coord in zona["merges"]:
        ws.merge_cells(coord)
    for letra, ancho in zona["anchos"].items():
        ws.column_dimensions[letra].width = ancho


def reemplazar_hoja(wb, nombre, turno, ventas):
    """Reconstruye solo la pestaña del turno, conservando su posición y las
    anotaciones manuales del usuario (columna P en adelante). No toca otras pestañas."""
    pos = None
    zona = None
    if nombre in wb.sheetnames:
        pos = wb.sheetnames.index(nombre)
        zona = _leer_zona_manual(wb[nombre])
        del wb[nombre]
    ws = wb.create_sheet(nombre, pos)
    escribir_hoja(ws, turno, ventas)
    if zona:
        _restaurar_zona_manual(ws, zona)
    # quitar la hoja vacía por defecto de un libro nuevo
    if "Sheet" in wb.sheetnames and len(wb.sheetnames) > 1:
        del wb["Sheet"]
    return ws


# ------------------------------------------------------------------------ BD
def _ventas_cobradas(turno):
    from .models import Venta
    fin = turno.cerrado_en or timezone.now()
    return Venta.objects.filter(estado="COBRADA", fecha_hora__gte=turno.abierto_en,
                                fecha_hora__lte=fin)


def ventas_del_turno(turno):
    """Ventas COBRADAS del turno + ítems, en orden cronológico."""
    from .models import DetalleVenta

    cobradas = _ventas_cobradas(turno)  # mismo queryset (mismo 'ahora') para ventas e ítems
    ventas = list(cobradas.order_by("fecha_hora", "pk"))
    detalles = {}
    for d in (DetalleVenta.objects.filter(venta__in=cobradas)
              .select_related("producto").order_by("producto__nombre")):
        detalles.setdefault(d.venta_id, []).append((d.producto.nombre, d.cantidad))
    return [{"total": v.total, "metodo_pago": v.metodo_pago,
             "monto_efectivo": v.monto_efectivo, "monto_transferencia": v.monto_transferencia,
             "hora": timezone.localtime(v.fecha_hora).strftime("%H:%M"),
             "items": detalles.get(v.pk, [])}
            for v in ventas]


def _todos_los_turnos():
    from .models_turnos import Turno
    return list(Turno.objects.all())


def turno_de_fecha(fecha_hora):
    from django.db.models import Q
    from .models_turnos import Turno
    return (Turno.objects.filter(abierto_en__lte=fecha_hora)
            .filter(Q(cerrado_en__isnull=True) | Q(cerrado_en__gte=fecha_hora))
            .order_by("-abierto_en").first())


def _abrir_libro(ruta):
    if os.path.exists(ruta):
        try:
            return load_workbook(ruta)
        except Exception:
            logger.exception("Libro de caja ilegible; se conserva copia .bak y se crea uno nuevo")
            try:
                os.replace(ruta, ruta + ".bak")
            except OSError:
                pass
    return Workbook()


def actualizar_turno_sync(turno):
    """Actualiza la pestaña del turno. Devuelve dict con el resultado:
    {'estado': 'omitido'|'ok'|'permiso'|'error', 'filas', 'items', 'hoja'}"""
    if not ruta_caja():
        return {"estado": "omitido"}
    try:
        with _lock_caja:
            ventas = ventas_del_turno(turno)
            nombre = nombre_hoja(turno, _todos_los_turnos())
            ruta = ruta_libro(turno)
            ruta.parent.mkdir(parents=True, exist_ok=True)
            wb = _abrir_libro(str(ruta))
            reemplazar_hoja(wb, nombre, turno, ventas)
            if not guardar_atomico(wb, str(ruta)):
                return {"estado": "permiso", "hoja": nombre}
            return {"estado": "ok", "hoja": nombre, "ruta": str(ruta),
                    "filas": len(ventas), "items": sum(len(v["items"]) for v in ventas)}
    except Exception:
        logger.exception("Error actualizando Excel de caja")
        return {"estado": "error"}


def cerrar_y_verificar(turno):
    """Escritura síncrona al cerrar turno + verificación contra la BD
    (filas de ventas e ítems), releyendo lo que quedó en el archivo."""
    from .models import DetalleVenta

    res = actualizar_turno_sync(turno)
    if res["estado"] != "ok":
        return res
    cobradas = _ventas_cobradas(turno)
    esperadas = cobradas.count()
    items_bd = DetalleVenta.objects.filter(venta__in=cobradas).count()

    with _lock_caja:
        ws = load_workbook(res["ruta"])[res["hoja"]]
    filas = items = 0
    for r in range(PRIMERA_FILA, ws.max_row + 1):
        if isinstance(ws[f"A{r}"].value, int):
            filas += 1
            items += len([x for x in str(ws[f"C{r}"].value or "").split("\n") if x.startswith("-")])
    res.update(filas_archivo=filas, items_archivo=items, filas_bd=esperadas, items_bd=items_bd,
               verificado=(filas == esperadas and items == items_bd))
    if not res["verificado"]:
        logger.error("Excel de caja no coincide con BD: %s", res)
    return res


# ------------------------------------------------------- exportación manual
def nombre_archivo_turno(turno):
    """Control_Caja_<DD-MM-AA>_<M|T|N>.xlsx"""
    return f"Control_Caja_{_local(turno.abierto_en).strftime('%d-%m-%y')}_{inicial_turno(turno)}.xlsx"


def exportar_turno_bytes(turno):
    """Arma en memoria un .xlsx con la pestaña de ese turno (misma lógica y formato
    que el Excel automático), leyendo todas las ventas cobradas desde la BD."""
    wb = Workbook()
    reemplazar_hoja(wb, nombre_hoja(turno, _todos_los_turnos()), turno, ventas_del_turno(turno))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# --------------------------------------------------------------- disparadores
def _tarea(turno_pk):
    try:
        from .models_turnos import Turno
        t = Turno.objects.filter(pk=turno_pk).first()
        if t:
            actualizar_turno_sync(t)
    finally:
        connections.close_all()


def programar_actualizacion_turno(turno, retraso=0.5):
    """Segundo plano con debounce, tras el commit de la transacción actual."""
    if not ruta_caja() or turno is None:
        return
    pk = turno.pk

    def _lanzar():
        with _timers_lock:
            t = _timers.pop(pk, None)
            if t:
                t.cancel()
            t = threading.Timer(retraso, _tarea, args=(pk,))
            t.daemon = True
            _timers[pk] = t
            t.start()

    transaction.on_commit(_lanzar)


def programar_actualizacion_por_venta(venta):
    """Para cobrar/editar/anular: actualiza el turno de la fecha_hora de la venta."""
    if not ruta_caja():
        return
    programar_actualizacion_turno(turno_de_fecha(venta.fecha_hora))
