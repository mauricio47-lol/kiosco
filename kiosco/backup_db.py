"""Respaldo automático de la base SQLite en la carpeta de Google Drive.

Usa la misma carpeta base que el respaldo del catálogo y los Excel de caja
(RUTA_CARPETA_DRIVE, o RUTA_EXCEL_CATALOGO / RUTA_EXCEL_CAJA por compatibilidad) y deja
los archivos en <carpeta Drive>/Respaldos/Base_Datos/db_kiosco_<YYYY-MM-DD_HH-MM>.sqlite3.
"""
import logging
import os
import sqlite3
import threading
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from .excel_catalogo import carpeta_cajas, carpeta_respaldos

logger = logging.getLogger(__name__)

PREFIJO = "db_kiosco_"
MAX_RESPALDOS = 20
_lock_respaldo = threading.Lock()


def carpeta_base_datos():
    """<Drive>/Respaldos/Base_Datos o None si no hay ninguna carpeta configurada en .env."""
    respaldos = carpeta_respaldos()
    if respaldos is None:
        cajas = carpeta_cajas()
        if cajas is None:
            return None
        respaldos = cajas.parent / "Respaldos"
    return respaldos / "Base_Datos"


def _ruta_base_origen():
    """Ruta del archivo SQLite activo, o None si la BD no es SQLite."""
    cfg = settings.DATABASES["default"]
    if "sqlite" not in cfg.get("ENGINE", ""):
        return None
    nombre = str(cfg.get("NAME") or "")
    if not nombre or nombre == ":memory:":
        return None
    return Path(nombre)


def _rotar(carpeta, max_respaldos, conservar):
    """FIFO por st_mtime: borra los más antiguos y nunca el respaldo recién creado."""
    archivos = []
    for p in carpeta.glob(f"{PREFIJO}*.sqlite3"):
        if p == conservar:
            continue
        try:
            archivos.append((p.stat().st_mtime, p))
        except OSError:
            continue
    archivos.sort(key=lambda t: t[0])
    sobran = len(archivos) - (max(int(max_respaldos), 1) - 1)
    for _, p in archivos[: max(sobran, 0)]:
        try:
            p.unlink()
        except OSError:
            logger.warning("No se pudo borrar el respaldo viejo %s", p)


def respaldar_base_datos(max_respaldos=MAX_RESPALDOS):
    """Copia consistente de la BD con la API de backup de SQLite.

    Devuelve la Path del respaldo creado, o None si no hay carpeta de Drive configurada
    (o la BD no es SQLite). Si falla el disco/red lanza la excepción: quien llama decide
    cómo avisar sin bloquear su operación.
    """
    carpeta = carpeta_base_datos()
    origen = _ruta_base_origen()
    if carpeta is None or origen is None:
        return None

    carpeta.mkdir(parents=True, exist_ok=True)
    ahora = timezone.localtime()
    nombre = f"{PREFIJO}{ahora.strftime('%Y-%m-%d_%H-%M')}.sqlite3"
    destino = carpeta / nombre
    tmp = carpeta / f"~tmp_db_{nombre}"

    with _lock_respaldo:
        try:
            src = sqlite3.connect(str(origen))
            try:
                dst = sqlite3.connect(str(tmp))
                try:
                    src.backup(dst)
                finally:
                    dst.close()
            finally:
                src.close()
            os.replace(tmp, destino)
        except Exception:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            raise
        _rotar(carpeta, max_respaldos, destino)
    return destino
