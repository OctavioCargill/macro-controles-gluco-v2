"""Registro de ejecuciones compartido entre las instalaciones de Glucovil."""

import csv
import getpass
import io
import logging
import math
import os
import socket
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from services.auditoria import APP_DATA_PATH, escribir_log_auditoria

logger = logging.getLogger(__name__)
RUTA_AUDITORIA = APP_DATA_PATH / "auditoria_ejecuciones.csv"
RUTA_BLOQUEO = APP_DATA_PATH / ".auditoria_ejecuciones.lock.json"
COLUMNAS = (
    "timestamp", "fecha", "hora", "usuario_windows", "usuario_login", "nombre_pc", "modulo",
    "resultado", "duracion_segundos", "cantidad_procesada", "observaciones",
    "liquidaciones_controladas", "liquidaciones_observadas", "transferencias_generadas",
    "echeq_generados", "monto_transferencias", "monto_echeq", "monto_liberado",
    "documentos_procesados",
)


class ErrorRegistroAuditoria(OSError):
    """La ejecución terminó pero no fue posible persistir su registro de auditoría."""


def registrar_error_log(mensaje):
    try:
        escribir_log_auditoria(mensaje)
    except OSError:
        logger.exception("No se pudo guardar un error en auditoria.log")


@contextmanager
def _bloqueo_archivo(ruta):
    """Bloqueo de byte compartido en SMB para serializar escritores de distintas PCs."""
    ruta = Path(ruta)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(str(ruta), os.O_CREAT | os.O_RDWR, 0o666)
    try:
        if os.name == "nt":
            import msvcrt

            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b"{}")
                os.fsync(descriptor)
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def _usuario_login():
    try:
        return os.getlogin()
    except (OSError, AttributeError):
        return ""


def _metadatos(modulo, resultado, duracion):
    fila = {
        "cantidad_procesada": 0,
        "observaciones": "",
        "liquidaciones_controladas": "",
        "liquidaciones_observadas": "",
        "transferencias_generadas": "",
        "echeq_generados": "",
        "monto_transferencias": "",
        "monto_echeq": "",
        "monto_liberado": "",
        "documentos_procesados": 0,
    }
    if modulo == "CONTROL":
        df = resultado.get("df")
        fila["cantidad_procesada"] = len(df) if df is not None else 0
        fila["documentos_procesados"] = fila["cantidad_procesada"]
        resumen = resultado.get("resumen", {})
        fila["liquidaciones_controladas"] = resumen.get("macro", 0)
        fila["liquidaciones_observadas"] = resumen.get("manual", 0)
        fila["observaciones"] = (
            f"Control: {resumen.get('total', 0)} documentos; "
            f"{resumen.get('macro', 0)} control macro y {resumen.get('manual', 0)} control manual."
        )
    elif modulo == "NETTING":
        estadisticas = getattr(resultado, "estadisticas", {})
        fila["cantidad_procesada"] = estadisticas.get("filas_24", 0) + estadisticas.get("filas_48", 0)
        fila["documentos_procesados"] = fila["cantidad_procesada"]
        fila["observaciones"] = (
            f"Propuestas generadas: {estadisticas.get('propuestas_24', 0)} de 24 hs y "
            f"{estadisticas.get('propuestas_48', 0)} de 48 hs."
        )
    elif modulo == "LIBERACION":
        paquetes = getattr(resultado, "paquetes", [])
        fila["cantidad_procesada"] = sum(len(p.get("filas", [])) for p in paquetes)
        fila["documentos_procesados"] = fila["cantidad_procesada"]
        transferencias = echeq = total_liberado = 0.0
        n_transferencias = n_echeq = 0
        try:
            from liberacion.motor import A_LIBERAR_EN_E1, ya_liberado
            from liberacion.totales import ECHEQ, TRANSFERENCIA, tipo_de_pago

            for paquete in paquetes:
                filas_paquete = paquete.get("filas", [])
                if not filas_paquete or paquete.get("control") not in A_LIBERAR_EN_E1 or ya_liberado(filas_paquete[0]):
                    continue
                for linea in paquete.get("lineas_067", []):
                    importe = float(linea.get("importe") or 0)
                    tipo = tipo_de_pago(linea.get("nombre_instrumento"), linea.get("instrumento"))
                    if tipo == TRANSFERENCIA:
                        transferencias += importe
                        n_transferencias += 1
                    elif tipo == ECHEQ:
                        echeq += importe
                        n_echeq += 1
                total_liberado += float(paquete.get("neto") or 0)
        except (ImportError, KeyError, TypeError, ValueError):
            logger.exception("No se pudieron derivar los importes de la corrida de liberación")
            registrar_error_log("ERROR de auditoría: no se pudieron derivar importes de Liberación.")
        fila["transferencias_generadas"] = n_transferencias
        fila["echeq_generados"] = n_echeq
        fila["monto_transferencias"] = round(transferencias, 2)
        fila["monto_echeq"] = round(echeq, 2)
        fila["monto_liberado"] = round(total_liberado, 2)
        fila["observaciones"] = (
            f"Paquetes evaluados: {len(paquetes)}; líneas de transferencia: {n_transferencias}; "
            f"líneas eCheq: {n_echeq}."
        )
    fila["duracion_segundos"] = round(max(0.0, duracion), 3)
    return fila


def registrar_ejecucion(
    modulo, resultado, duracion_segundos, observaciones=None, estado="OK", fecha_hora=None
):
    """Agrega una fila al CSV común; los fallos de escritura se informan explícitamente."""
    ahora = fecha_hora or datetime.now().astimezone()
    try:
        usuario = getpass.getuser()
    except Exception:
        usuario = os.environ.get("USERNAME", "desconocido")
    fila = {
        "timestamp": ahora.isoformat(timespec="seconds"),
        "fecha": ahora.strftime("%Y-%m-%d"),
        "hora": ahora.strftime("%H:%M:%S"),
        "usuario_windows": usuario,
        "usuario_login": _usuario_login(),
        "nombre_pc": socket.gethostname(),
        "modulo": str(modulo).upper(),
        "resultado": estado,
        **_metadatos(str(modulo).upper(), resultado, duracion_segundos),
    }
    if estado != "OK":
        fila["cantidad_procesada"] = ""
        fila["documentos_procesados"] = ""
    if observaciones:
        fila["observaciones"] = str(observaciones)

    try:
        RUTA_AUDITORIA.parent.mkdir(parents=True, exist_ok=True)
        with _bloqueo_archivo(RUTA_BLOQUEO):
            existe_con_datos = RUTA_AUDITORIA.exists() and RUTA_AUDITORIA.stat().st_size > 0
            salida = io.StringIO(newline="")
            escritor = csv.DictWriter(salida, fieldnames=COLUMNAS, extrasaction="ignore")
            if not existe_con_datos:
                escritor.writeheader()
            escritor.writerow(fila)
            with RUTA_AUDITORIA.open("a", encoding="utf-8", newline="") as archivo:
                archivo.write(salida.getvalue())
                archivo.flush()
                os.fsync(archivo.fileno())
    except OSError as exc:
        logger.exception("No se pudo escribir el registro de auditoría en %s", RUTA_AUDITORIA)
        registrar_error_log(f"ERROR de auditoría: no se pudo escribir {RUTA_AUDITORIA}: {exc}")
        raise ErrorRegistroAuditoria(
            f"El proceso finalizó, pero no se pudo guardar la auditoría en {RUTA_AUDITORIA}: {exc}"
        ) from exc
    return fila


def ejecutar_con_auditoria(modulo, funcion):
    """Ejecuta una operación sin cambiar su lógica y registra éxito o excepción."""
    inicio = time.monotonic()
    inicio_fecha_hora = datetime.now().astimezone()
    try:
        resultado = funcion()
    except Exception as exc:
        logger.exception("Falló la ejecución de %s", modulo)
        duracion = time.monotonic() - inicio
        try:
            registrar_ejecucion(
                modulo, {}, duracion,
                observaciones=f"{type(exc).__name__}: {exc}",
                estado="ERROR",
                fecha_hora=inicio_fecha_hora,
            )
        except Exception:
            logger.exception("Falló también el registro de auditoría del error de %s", modulo)
        registrar_error_log(f"ERROR en {str(modulo).upper()}: {type(exc).__name__}: {exc}")
        raise
    registrar_ejecucion(modulo, resultado, time.monotonic() - inicio, fecha_hora=inicio_fecha_hora)
    return resultado


def cargar_ejecuciones():
    if not RUTA_AUDITORIA.is_file():
        return []
    try:
        with _bloqueo_archivo(RUTA_BLOQUEO):
            with RUTA_AUDITORIA.open("r", encoding="utf-8-sig", newline="") as archivo:
                return list(csv.DictReader(archivo))
    except (OSError, csv.Error):
        logger.exception("No se pudo leer el archivo de auditoría %s", RUTA_AUDITORIA)
        raise


def guardar_config_ahorro(valores):
    """Persiste configuración editable en JSON, sin crear una base de datos."""
    ruta = APP_DATA_PATH / "config_ahorro_operacional.json"
    import json

    if not isinstance(valores, dict):
        raise ValueError("La configuración de ahorro debe ser un objeto.")
    for modulo in ("CONTROL", "NETTING", "LIBERACION"):
        try:
            minutos = float(valores[modulo])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"El tiempo manual de {modulo} debe ser numérico.") from exc
        if not math.isfinite(minutos) or minutos < 0:
            raise ValueError(f"El tiempo manual de {modulo} debe ser finito y no negativo.")
    ruta.parent.mkdir(parents=True, exist_ok=True)
    with _bloqueo_archivo(RUTA_BLOQUEO):
        temporal = ruta.with_suffix(".json.tmp")
        temporal.write_text(json.dumps(valores, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(str(temporal), str(ruta))


def cargar_config_ahorro():
    import json

    ruta = APP_DATA_PATH / "config_ahorro_operacional.json"
    predeterminados = {"CONTROL": 45, "NETTING": 20, "LIBERACION": 30}
    try:
        valores = json.loads(ruta.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return predeterminados
    except (OSError, ValueError):
        logger.exception("No se pudo leer la configuración del indicador de ahorro (%s)", ruta)
        raise
    if not isinstance(valores, dict):
        raise ValueError(f"La configuración de ahorro debe ser un objeto JSON: {ruta}")
    for modulo, minutos in predeterminados.items():
        try:
            valor = float(valores.get(modulo, minutos))
        except (TypeError, ValueError):
            raise ValueError(f"El tiempo manual de {modulo} debe ser numérico.")
        if not math.isfinite(valor) or valor < 0:
            raise ValueError(f"El tiempo manual de {modulo} debe ser finito y no negativo.")
        predeterminados[modulo] = valor
    return predeterminados


def calcular_ahorro(filas, tiempos_manuales):
    resumen = []
    for fila in filas:
        try:
            manual = float(tiempos_manuales.get(str(fila.get("modulo", "")).upper(), 0))
            real = max(0.0, float(fila.get("duracion_segundos") or 0) / 60)
        except (TypeError, ValueError):
            logger.warning("Registro de auditoría con duración inválida: %r", fila)
            continue
        resumen.append({
            **fila,
            "tiempo_manual": manual,
            "tiempo_real": real,
            "tiempo_ahorrado": max(0.0, manual - real),
        })
    return resumen


def exportar_kpi(filas, destino):
    """Exporta el detalle de ahorro a Excel."""
    import pandas as pd

    detalle = calcular_ahorro(filas, cargar_config_ahorro())
    columnas = {
        "fecha": "Fecha", "usuario_windows": "Usuario", "nombre_pc": "Equipo", "modulo": "Módulo",
        "tiempo_manual": "Tiempo Manual", "tiempo_real": "Tiempo Real", "tiempo_ahorrado": "Tiempo Ahorrado",
    }
    pd.DataFrame([{destino: fila.get(origen, "") for origen, destino in columnas.items()} for fila in detalle],
                 columns=list(columnas.values())).to_excel(destino, index=False)
    return Path(destino)
