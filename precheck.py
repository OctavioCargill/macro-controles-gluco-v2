"""Validaciones de insumos previas a los procesos productivos."""

import logging
import time
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from services.auditoria import APP_DATA_PATH, APP_ROOT, resolver_ruta_recurso
from services.auditoria_ejecuciones import registrar_error_log

logger = logging.getLogger(__name__)

COLUMNAS_MINIMAS = {
    "044": ("Numero Doc", "Contrato", "Tipo Doc", "Fecha Pago"),
    "090": ("Contrato",),
    "Historico de Controlados": ("ID CORTO", "ID LARGO"),
    "Historico de Pagados": ("ID CORTO", "ID LARGO"),
}
FORMATOS_ADMITIDOS = {
    "044": (".xlsx", ".xlsm", ".xlsb", ".xls"),
    "090": (".xlsx", ".xlsm", ".xlsb", ".xls"),
    "077": (".xlsx", ".xlsm", ".xlsb", ".xls", ".csv"),
    "020": (".xlsx", ".xlsm", ".xlsb", ".xls", ".csv"),
    "067": (".xlsx", ".xlsm", ".xlsb", ".xls", ".csv"),
    "Propuestas": (".xlsx", ".xlsm", ".xlsb", ".xls", ".csv"),
    "Historico de Controlados": (".xlsx", ".xlsm", ".xlsb", ".xls", ".csv"),
    "Historico de Pagados": (".xlsx", ".xlsm", ".xlsb", ".xls"),
}
ARCHIVOS_POR_MODULO = {
    "CONTROL": ("044", "090", "077", "Historico de Controlados", "Historico de Pagados"),
    "NETTING": ("Historico de Controlados", "077", "090", "Historico de Pagados"),
    "LIBERACION": ("Propuestas", "020", "067", "Historico de Controlados", "Historico de Pagados"),
}


def _historico_default():
    ruta = APP_DATA_PATH / "Historico_Documentos_Controlados.xlsx"
    if ruta.is_file():
        return ruta
    return resolver_ruta_recurso(
        "Historico_Documentos_Controlados", base_dir=APP_ROOT, subdir="data",
        extensiones=[".xlsb", ".xlsx", ".xls", ".csv"],
    ) or ruta


def _normalizar_columna(valor):
    texto = unicodedata.normalize("NFKD", str(valor or "")).encode("ascii", "ignore").decode()
    return " ".join(texto.replace("_", " ").replace("\n", " ").strip().casefold().split())


def _leer_encabezados(ruta, nombre):
    sufijo = ruta.suffix.lower()
    if sufijo == ".csv":
        muestra = pd.read_csv(ruta, header=None, nrows=15, encoding="utf-8-sig")
    elif nombre in ("044", "090"):
        muestra = pd.read_excel(ruta, header=None, nrows=5)
        if len(muestra.index) <= 2:
            return set()
        return {_normalizar_columna(valor) for valor in muestra.iloc[2].tolist() if pd.notna(valor)}
    else:
        muestra = pd.read_excel(ruta, header=None, nrows=15)
    requeridas = {_normalizar_columna(columna) for columna in COLUMNAS_MINIMAS.get(nombre, ())}
    for _, fila in muestra.iterrows():
        encontradas = {_normalizar_columna(valor) for valor in fila.tolist() if pd.notna(valor)}
        if requeridas.issubset(encontradas):
            return encontradas
    return {_normalizar_columna(valor) for valor in muestra.iloc[0].tolist() if pd.notna(valor)} if not muestra.empty else set()


def _leer_encabezados_reintentando(ruta, nombre, intentos=3):
    for intento in range(intentos):
        try:
            return _leer_encabezados(ruta, nombre)
        except PermissionError:
            if intento == intentos - 1:
                raise
            time.sleep(0.25 * (intento + 1))


def construir_rutas_precheck(modulo, rutas):
    """Completa las rutas requeridas por cada operación usando las selecciones existentes."""
    modulo = str(modulo).upper()
    rutas = dict(rutas or {})
    historico = rutas.get("Historico de Controlados") or rutas.get("historico")
    if not historico or not Path(historico).is_file():
        historico = _historico_default()
    pagados = rutas.get("Historico de Pagados") or rutas.get("pagados")
    if not pagados or not Path(pagados).is_file():
        pagados = APP_DATA_PATH / "historico_pagados.xlsx"
    rutas["Historico de Controlados"] = historico
    rutas["Historico de Pagados"] = pagados
    if modulo == "CONTROL":
        rutas.setdefault("044", "")
        rutas.setdefault("090", "")
        rutas.setdefault("077", "")
    elif modulo == "NETTING":
        rutas.setdefault("090", "")
        rutas.setdefault("077", "")
    elif modulo == "LIBERACION":
        rutas["Propuestas"] = rutas.get("propuestas") or rutas.get("Propuestas") or ""
        rutas["020"] = rutas.get("020") or ""
        rutas["067"] = rutas.get("067") or ""
    else:
        raise ValueError(f"Módulo de precheck desconocido: {modulo}")
    return rutas


def validar_precheck(modulo, rutas=None, ahora=None):
    """Devuelve las filas de estado y marca los errores que impiden procesar."""
    modulo = str(modulo).upper()
    rutas = construir_rutas_precheck(modulo, rutas)
    ahora = ahora or datetime.now().astimezone()
    filas = []
    for nombre in ARCHIVOS_POR_MODULO[modulo]:
        valor_ruta = rutas.get(nombre)
        ruta = Path(valor_ruta).expanduser() if valor_ruta else None
        fila = {
            "archivo": nombre,
            "ruta": str(ruta) if ruta else "",
            "estado": "ERROR",
            "tamano": 0,
            "creacion": "",
            "modificacion": "",
            "observacion": "",
        }
        if ruta is None or not ruta.is_file():
            fila["observacion"] = "Archivo requerido inexistente."
            filas.append(fila)
            continue
        try:
            stat = ruta.stat()
            fila["tamano"] = stat.st_size
            fila["creacion"] = datetime.fromtimestamp(stat.st_ctime).astimezone().strftime("%d/%m/%Y %H:%M")
            modificacion = datetime.fromtimestamp(stat.st_mtime).astimezone()
            fila["modificacion"] = modificacion.strftime("%d/%m/%Y %H:%M")
            if stat.st_size <= 0:
                fila["observacion"] = "El archivo está vacío (0 bytes)."
                filas.append(fila)
                continue
            formatos = FORMATOS_ADMITIDOS[nombre]
            if nombre == "Historico de Controlados" and modulo == "CONTROL":
                formatos = (".xlsx", ".xlsm", ".xlsb", ".xls")
            if ruta.suffix.lower() not in formatos:
                fila["observacion"] = (
                    f"Formato {ruta.suffix or '(sin extensión)'} no admitido para este archivo. "
                    f"Usá: {', '.join(formatos)}."
                )
                filas.append(fila)
                continue
            requeridas = COLUMNAS_MINIMAS.get(nombre)
            if requeridas:
                encontradas = _leer_encabezados_reintentando(ruta, nombre)
                faltantes = [col for col in requeridas if _normalizar_columna(col) not in encontradas]
                if faltantes:
                    fila["observacion"] = "Faltan columnas mínimas: " + ", ".join(faltantes)
                    filas.append(fila)
                    continue
            if ahora - modificacion > timedelta(hours=24):
                fila["estado"] = "ADVERTENCIA"
                fila["observacion"] = "Archivo con más de 24 horas desde su modificación."
            else:
                fila["estado"] = "OK"
                fila["observacion"] = "Archivo y estructura correctos."
        except Exception as exc:
            logger.exception("No se pudo validar el archivo requerido %s", ruta)
            if isinstance(exc, PermissionError):
                fila["observacion"] = (
                    "Permiso denegado al leer el archivo. Cerralo en Excel, verificá el acceso y la "
                    f"sincronización de OneDrive, y volvé a intentar. Detalle: {exc}"
                )
            else:
                fila["observacion"] = f"No se pudo validar el archivo: {exc}"
            registrar_error_log(f"ERROR de precheck en {ruta}: {type(exc).__name__}: {exc}")
        filas.append(fila)
    return filas


def hay_errores_criticos(filas):
    return any(fila["estado"] == "ERROR" for fila in filas)
