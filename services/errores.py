"""Registro de errores e inconsistencias de Glucovil (Controlar, Netting, Liberación y reportes).

Cómo se guarda
--------------
Cada PC escribe solo su propio archivo, ``<carpeta de datos>/registro_errores/<PC>.csv``, y la pantalla
«Errores e inconsistencias» junta los de todas las PC. Así dos usuarios nunca escriben el mismo archivo
(ni OneDrive/SharePoint genera copias en conflicto, ni un Excel abierto traba el registro).

Cada renglón es un evento:
    DETECTADO   la app encontró el problema (se anota una vez por día y por PC, aunque se corra varias veces)
    RESUELTO    un usuario lo dio por resuelto (con comentario)
    REABIERTO   un usuario lo volvió a abrir
    COMENTARIO  nota agregada sin cambiar el estado

El estado de cada problema se arma con sus eventos: el último RESUELTO/REABIERTO manda. Si un problema de
reporte o un error de la app vuelve a aparecer después de resuelto, se reabre solo; una inconsistencia de una
liquidación ya revisada no (queda resuelta, pero se ve que apareció de nuevo en «Última vez»).

Registrar nunca frena un proceso: si no se puede escribir, se guarda en config/ y se reintenta después.
"""

import csv
import getpass
import hashlib
import io
import json
import logging
import os
import queue
import socket
import threading
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from services.auditoria import APP_CONFIG_PATH, APP_DATA_PATH

logger = logging.getLogger(__name__)

# Procesos
CONTROL = "Controlar"
NETTING = "Netting"
LIBERACION = "Liberación"
GENERAL = "General"
PROCESOS = (CONTROL, NETTING, LIBERACION, GENERAL)

# Tipos
INCONSISTENCIA = "Inconsistencia"
REPORTE = "Reporte / archivo"
ERROR_APP = "Error de la app"
TIPOS = (INCONSISTENCIA, REPORTE, ERROR_APP)
TIPOS_QUE_SE_REABREN = (REPORTE, ERROR_APP)

# Estados
PENDIENTE = "Pendiente"
RESUELTO = "Resuelto"

# Eventos
DETECTADO = "DETECTADO"
EV_RESUELTO = "RESUELTO"
EV_REABIERTO = "REABIERTO"
EV_COMENTARIO = "COMENTARIO"

COLUMNAS = ("momento", "evento", "clave", "proceso", "etapa", "tipo", "referencia", "detalle", "archivo",
            "usuario", "pc", "comentario")
CARPETA = "registro_errores"
LARGO_DETALLE = 600


def carpeta_registro():
    return Path(APP_DATA_PATH) / CARPETA


def _archivo_pendientes():
    return Path(APP_CONFIG_PATH) / "errores_sin_guardar.jsonl"


def _usuario():
    try:
        return getpass.getuser()
    except Exception:
        return os.environ.get("USERNAME", "desconocido")


def _pc():
    try:
        return socket.gethostname() or "PC"
    except OSError:
        return "PC"


def _nombre_archivo(pc=None):
    limpio = "".join(c if c.isalnum() or c in "-_" else "_" for c in (pc or _pc()))
    return f"{limpio or 'PC'}.csv"


def _normalizar(texto):
    texto = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode()
    return " ".join(texto.casefold().split())


def clave_de(proceso, tipo, referencia, detalle):
    base = "|".join(_normalizar(v) for v in (proceso, tipo, referencia, detalle))
    return hashlib.sha1(base.encode("utf-8")).hexdigest()[:10].upper()


@dataclass
class Hallazgo:
    """Un problema detectado por la app, listo para anotar."""
    proceso: str
    etapa: str
    tipo: str
    detalle: str
    referencia: str = ""
    archivo: str = ""

    def __post_init__(self):
        self.detalle = " ".join(str(self.detalle or "").split())[:LARGO_DETALLE]
        self.referencia = " ".join(str(self.referencia or "").split())
        self.archivo = Path(str(self.archivo)).name if self.archivo else ""

    @property
    def clave(self):
        return clave_de(self.proceso, self.tipo, self.referencia, self.detalle)


@dataclass
class Problema:
    """Estado actual de un problema (resultado de juntar sus eventos)."""
    clave: str
    proceso: str
    etapa: str
    tipo: str
    referencia: str
    detalle: str
    archivo: str = ""
    detectado: datetime = None
    ultima_vez: datetime = None
    dias: int = 0
    detectado_por: str = ""
    estado: str = PENDIENTE
    resuelto_por: str = ""
    resuelto_el: datetime = None
    comentario: str = ""
    historial: list = field(default_factory=list)     # [(momento, evento, usuario, comentario)]


# ---------------------------------------------------------------- escritura

_cerrojo = threading.Lock()
_anotados_hoy = set()            # (fecha, clave) ya anotados como DETECTADO por esta PC
_cache_cargado = None            # fecha con la que se cargó _anotados_hoy


def _cargar_anotados_hoy(ruta):
    global _cache_cargado
    hoy = date.today()
    if _cache_cargado == (hoy, str(ruta)):
        return
    _anotados_hoy.clear()
    _cache_cargado = (hoy, str(ruta))
    if not ruta.is_file():
        return
    try:
        with ruta.open("r", encoding="utf-8-sig", newline="") as archivo:
            for fila in csv.DictReader(archivo):
                if fila.get("evento") == DETECTADO and str(fila.get("momento", "")).startswith(hoy.isoformat()):
                    _anotados_hoy.add((hoy, fila.get("clave")))
    except (OSError, csv.Error):
        logger.exception("No se pudo leer %s", ruta)


def _fila(evento, hallazgo=None, clave="", comentario="", momento=None):
    momento = momento or datetime.now()
    datos = {
        "momento": momento.isoformat(timespec="seconds"), "evento": evento, "clave": clave,
        "usuario": _usuario(), "pc": _pc(), "comentario": " ".join(str(comentario or "").split()),
    }
    if hallazgo is not None:
        datos.update(clave=hallazgo.clave, proceso=hallazgo.proceso, etapa=hallazgo.etapa, tipo=hallazgo.tipo,
                     referencia=hallazgo.referencia, detalle=hallazgo.detalle, archivo=hallazgo.archivo)
    return {c: datos.get(c, "") for c in COLUMNAS}


def _agregar_filas(filas):
    """Agrega renglones al CSV de esta PC. Si no se puede, los deja en config/ para el próximo intento."""
    if not filas:
        return True
    pendientes = _leer_pendientes()
    todas = pendientes + filas
    ruta = carpeta_registro() / _nombre_archivo()
    try:
        ruta.parent.mkdir(parents=True, exist_ok=True)
        nuevo = not ruta.exists() or ruta.stat().st_size == 0
        salida = io.StringIO(newline="")
        escritor = csv.DictWriter(salida, fieldnames=COLUMNAS, extrasaction="ignore")
        if nuevo:
            escritor.writeheader()
        escritor.writerows(todas)
        with ruta.open("a", encoding="utf-8", newline="") as archivo:
            archivo.write(salida.getvalue())
        if pendientes:
            _archivo_pendientes().unlink(missing_ok=True)
        return True
    except OSError:
        logger.exception("No se pudo escribir el registro de errores en %s; se guarda para después", ruta)
        try:
            destino = _archivo_pendientes()
            destino.parent.mkdir(parents=True, exist_ok=True)
            with destino.open("a", encoding="utf-8") as archivo:
                for fila in filas:
                    archivo.write(json.dumps(fila, ensure_ascii=False) + "\n")
        except OSError:
            logger.exception("Tampoco se pudo guardar el registro de errores en config/")
        return False


def _leer_pendientes():
    ruta = _archivo_pendientes()
    if not ruta.is_file():
        return []
    filas = []
    try:
        for linea in ruta.read_text(encoding="utf-8").splitlines():
            if linea.strip():
                filas.append(json.loads(linea))
    except (OSError, ValueError):
        logger.exception("No se pudo leer %s", ruta)
    return filas


def anotar(hallazgos):
    """Anota los problemas detectados (sin repetir el mismo problema dos veces en el día). Nunca lanza error."""
    try:
        hallazgos = [h for h in hallazgos if h and h.detalle]
        if not hallazgos:
            return 0
        with _cerrojo:
            ruta = carpeta_registro() / _nombre_archivo()
            _cargar_anotados_hoy(ruta)
            hoy = date.today()
            filas, vistas = [], set()
            for hallazgo in hallazgos:
                clave = hallazgo.clave
                if (hoy, clave) in _anotados_hoy or clave in vistas:
                    continue
                vistas.add(clave)
                filas.append(_fila(DETECTADO, hallazgo))
            if filas:
                _agregar_filas(filas)        # si no se pudo escribir, quedó en config/ para el próximo intento
                _anotados_hoy.update((hoy, f["clave"]) for f in filas)
            return len(filas)
    except Exception:
        logger.exception("No se pudo anotar en el registro de errores")
        return 0


_cola = queue.Queue()
_hilo = None


def _trabajar():
    while True:
        lote = _cola.get()
        try:
            anotar(lote)
        finally:
            _cola.task_done()


def anotar_en_segundo_plano(hallazgos):
    """Igual que anotar(), pero sin demorar la pantalla (la carpeta puede estar en OneDrive/SharePoint)."""
    global _hilo
    hallazgos = list(hallazgos or [])
    if not hallazgos:
        return
    if _hilo is None or not _hilo.is_alive():
        _hilo = threading.Thread(target=_trabajar, name="registro-errores", daemon=True)
        _hilo.start()
    _cola.put(hallazgos)


def esperar_anotaciones(timeout=None):
    """Espera a que se terminen de guardar las anotaciones en segundo plano (tests y antes de leer)."""
    if _hilo is None:
        return
    if timeout is None:
        _cola.join()
        return
    limite = datetime.now().timestamp() + timeout
    while _cola.unfinished_tasks and datetime.now().timestamp() < limite:
        threading.Event().wait(0.05)


def resolver(claves, comentario=""):
    return _agregar_filas([_fila(EV_RESUELTO, clave=c, comentario=comentario) for c in claves])


def reabrir(claves, comentario=""):
    return _agregar_filas([_fila(EV_REABIERTO, clave=c, comentario=comentario) for c in claves])


def comentar(clave, comentario):
    return _agregar_filas([_fila(EV_COMENTARIO, clave=clave, comentario=comentario)])


# ---------------------------------------------------------------- lectura

def _momento(texto):
    try:
        return datetime.fromisoformat(str(texto))
    except (TypeError, ValueError):
        return None


def leer_eventos(carpeta=None):
    carpeta = Path(carpeta) if carpeta else carpeta_registro()
    eventos = []
    archivos = sorted(carpeta.glob("*.csv")) if carpeta.is_dir() else []
    for ruta in archivos:
        try:
            with ruta.open("r", encoding="utf-8-sig", newline="") as archivo:
                eventos.extend(csv.DictReader(archivo))
        except (OSError, csv.Error, UnicodeDecodeError):
            logger.exception("No se pudo leer el registro de errores %s", ruta)
    eventos.extend(_leer_pendientes() if carpeta == carpeta_registro() else [])
    eventos = [e for e in eventos if e.get("clave") and _momento(e.get("momento"))]
    eventos.sort(key=lambda e: _momento(e["momento"]))
    return eventos


def problemas(carpeta=None):
    """Lista de problemas con su estado actual, los pendientes primero y lo más reciente arriba."""
    por_clave = {}
    for evento in leer_eventos(carpeta):
        clave, momento, tipo_evento = evento["clave"], _momento(evento["momento"]), evento.get("evento")
        usuario = f"{evento.get('usuario', '')} ({evento.get('pc', '')})".strip()
        problema = por_clave.get(clave)
        if tipo_evento == DETECTADO:
            if problema is None:
                problema = por_clave[clave] = Problema(
                    clave=clave, proceso=evento.get("proceso", ""), etapa=evento.get("etapa", ""),
                    tipo=evento.get("tipo", ""), referencia=evento.get("referencia", ""),
                    detalle=evento.get("detalle", ""), archivo=evento.get("archivo", ""),
                    detectado=momento, detectado_por=usuario)
            dia_anterior = problema.ultima_vez.date() if problema.ultima_vez else None
            if dia_anterior != momento.date():
                problema.dias += 1
            problema.ultima_vez = momento
            if evento.get("archivo"):
                problema.archivo = evento["archivo"]
            if (problema.estado == RESUELTO and problema.tipo in TIPOS_QUE_SE_REABREN
                    and problema.resuelto_el and momento > problema.resuelto_el):
                problema.estado = PENDIENTE
                problema.historial.append((momento, "Volvió a aparecer", usuario, ""))
                continue
        if problema is None:
            continue
        if tipo_evento == EV_RESUELTO:
            problema.estado, problema.resuelto_por, problema.resuelto_el = RESUELTO, usuario, momento
            if evento.get("comentario"):
                problema.comentario = evento["comentario"]
        elif tipo_evento == EV_REABIERTO:
            problema.estado, problema.resuelto_por, problema.resuelto_el = PENDIENTE, "", None
            if evento.get("comentario"):
                problema.comentario = evento["comentario"]
        elif tipo_evento == EV_COMENTARIO and evento.get("comentario"):
            problema.comentario = evento["comentario"]
        nombre = {DETECTADO: "Detectado", EV_RESUELTO: "Resuelto", EV_REABIERTO: "Reabierto",
                  EV_COMENTARIO: "Comentario"}.get(tipo_evento, tipo_evento)
        problema.historial.append((momento, nombre, usuario, evento.get("comentario", "")))
    lista = list(por_clave.values())
    lista.sort(key=lambda p: (p.estado != PENDIENTE, -(p.ultima_vez or datetime.min).timestamp()))
    return lista


def cantidad_pendientes(carpeta=None):
    try:
        return sum(1 for p in problemas(carpeta) if p.estado == PENDIENTE)
    except Exception:
        logger.exception("No se pudo contar los errores pendientes")
        return 0


def exportar_excel(lista, destino):
    import pandas as pd

    filas = [{
        "ID": p.clave, "Estado": p.estado, "Proceso": p.proceso, "Etapa": p.etapa, "Tipo": p.tipo,
        "Referencia": p.referencia, "Detalle": p.detalle, "Archivo": p.archivo,
        "Detectado": p.detectado, "Detectado por": p.detectado_por, "Última vez": p.ultima_vez,
        "Días en que apareció": p.dias, "Resuelto por": p.resuelto_por, "Resuelto el": p.resuelto_el,
        "Comentario": p.comentario,
    } for p in lista]
    destino = Path(destino)
    with pd.ExcelWriter(destino, engine="openpyxl") as escritor:
        pd.DataFrame(filas, columns=list(filas[0]) if filas else ["ID"]).to_excel(
            escritor, index=False, sheet_name="Errores")
        hoja = escritor.sheets["Errores"]
        anchos = {"A": 12, "B": 11, "C": 11, "D": 22, "E": 18, "F": 30, "G": 80, "H": 28, "I": 18, "J": 22,
                  "K": 18, "L": 10, "M": 22, "N": 18, "O": 40}
        for columna, ancho in anchos.items():
            hoja.column_dimensions[columna].width = ancho
        for celda in hoja["I"][1:] + hoja["K"][1:] + hoja["N"][1:]:
            celda.number_format = "dd/mm/yyyy hh:mm"
        hoja.freeze_panes = "A2"
        hoja.auto_filter.ref = hoja.dimensions
    return destino


# ---------------------------------------------------------------- de cada proceso a hallazgos

def _texto(valor):
    if valor is None:
        return ""
    if isinstance(valor, float):
        if valor != valor:          # NaN
            return ""
        if valor.is_integer():
            return str(int(valor))
    texto = str(valor).strip()
    return "" if texto.lower() in ("nan", "none", "nat") else texto


def _moneda(valor):
    try:
        texto = f"{float(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        return f"$ {texto}"
    except (TypeError, ValueError):
        return _texto(valor)


def de_excepcion(proceso, etapa, exc, archivo=""):
    """Error al correr un proceso. Los de lectura de reportes cuentan como «Reporte / archivo»."""
    from netting.cargas import ErrorDeCarga

    nombre = type(exc).__name__
    if isinstance(exc, (ErrorDeCarga, FileNotFoundError, PermissionError, ValueError, KeyError)):
        tipo = REPORTE
        detalle = str(exc) or nombre
        if isinstance(exc, PermissionError):
            detalle = f"No se pudo abrir o guardar un archivo (¿abierto en Excel?): {exc}"
    else:
        tipo = ERROR_APP
        detalle = f"{nombre}: {exc}"
    return Hallazgo(proceso, etapa, tipo, detalle, archivo=archivo)


def de_mensaje(proceso, etapa, mensaje, tipo=REPORTE, referencia="", archivo=""):
    return Hallazgo(proceso, etapa, tipo, mensaje, referencia=referencia, archivo=archivo)


def de_precheck(modulo, filas):
    proceso = {"CONTROL": CONTROL, "NETTING": NETTING, "LIBERACION": LIBERACION}.get(str(modulo).upper(), GENERAL)
    return [Hallazgo(proceso, "Precheck de archivos", REPORTE, f"{f.get('archivo')}: {f.get('observacion')}",
                     referencia=f.get("archivo", ""), archivo=f.get("ruta", ""))
            for f in filas if f.get("estado") == "ERROR"]


def _columna(df, *nombres):
    columnas = {_normalizar(c): c for c in df.columns}
    for nombre in nombres:
        if _normalizar(nombre) in columnas:
            return columnas[_normalizar(nombre)]
    for nombre in nombres:
        for normal, real in columnas.items():
            if _normalizar(nombre) in normal:
                return real
    return None


def de_control(df):
    """Liquidaciones que quedaron en CONTROL MANUAL, con su motivo (sin match 090, ya pagado, beneficiario…)."""
    if df is None or "RESULTADO_FINAL" not in getattr(df, "columns", []):
        return []
    col_doc = _columna(df, "Numero Doc")
    col_tipo = _columna(df, "Tipo Doc")
    col_contrato = _columna(df, "Contrato")
    col_nombre = _columna(df, "Razon Social Vendedor", "Nombre Vendedor", "Razon Social", "Vendedor")
    hallazgos = []
    manuales = df[df["RESULTADO_FINAL"].astype(str).str.upper() == "CONTROL MANUAL"]
    for _, fila in manuales.iterrows():
        motivo = _texto(fila.get("MOTIVO_CONTROL")) or "CONTROL MANUAL"
        doc = _texto(fila.get(col_doc)) if col_doc else ""
        partes = [f"Control manual: {motivo}"]
        if col_contrato and _texto(fila.get(col_contrato)):
            partes.append(f"contrato {_texto(fila.get(col_contrato))}")
        if col_nombre and _texto(fila.get(col_nombre)):
            partes.append(_texto(fila.get(col_nombre)))
        referencia = f"Doc {doc}" + (f" ({_texto(fila.get(col_tipo))})" if col_tipo and _texto(fila.get(col_tipo)) else "")
        hallazgos.append(Hallazgo(CONTROL, "Control de liquidaciones", INCONSISTENCIA, " · ".join(partes),
                                  referencia=referencia))
    return hallazgos


def de_validacion(numero_doc, validacion):
    """Datos de la liquidación distintos a la captura de la Power App o a la factura en PDF."""
    from validacion.comparador import DISTINTO

    origen = {"captura": "Captura Power App", "factura": "Factura PDF"}.get(validacion.origen, validacion.origen)
    hallazgos = []
    for resultado in validacion.resultados:
        if resultado.estado != DISTINTO:
            continue
        detalle = f"{resultado.titulo}: en la app {resultado.valor_app or '(vacío)'}, en la {origen.lower()} " \
                  f"{resultado.leido or '(no se leyó)'}"
        if resultado.nota:
            detalle += f" ({resultado.nota})"
        hallazgos.append(Hallazgo(CONTROL, f"Validación {origen}", INCONSISTENCIA, detalle,
                                  referencia=f"Doc {_texto(numero_doc)}", archivo=validacion.archivo))
    return hallazgos


def de_netting(resultado):
    """Avisos «REVISAR» del armado de propuestas."""
    fecha = getattr(resultado, "fecha_proceso", None)
    referencia = f"Proceso {fecha:%d/%m/%Y}" if fecha else ""
    return [Hallazgo(NETTING, "Armado de propuestas", INCONSISTENCIA, aviso, referencia=referencia)
            for aviso in getattr(getattr(resultado, "avisos", None), "revisar", [])]


def de_liberacion(resultado):
    """Paquetes que no se pueden liberar solos (MANUAL, COMPENSA-MANUAL, NO SE ENCONTRO) y avisos a revisar."""
    from liberacion.motor import COMPENSA_MANUAL, MANUAL, NO_SE_ENCONTRO, ya_liberado

    hallazgos = []
    for paquete in getattr(resultado, "paquetes", []):
        if not paquete.get("filas") or ya_liberado(paquete["filas"][0]):
            continue
        control = paquete.get("control")
        if control not in (MANUAL, COMPENSA_MANUAL, NO_SE_ENCONTRO):
            continue
        errores = "; ".join(f"doc {_texto(doc)} {_texto(tipo)}: {titulo} {_texto(valor)}"
                            for doc, tipo, titulo, valor in paquete.get("errores", [])[:6])
        if control == NO_SE_ENCONTRO:
            detalle = "El netting no se encontró en el 020 (no se generó en E1)"
        else:
            detalle = f"Control {control}" + (f": {errores}" if errores else "")
        referencia = f"Propuesta {_texto(paquete.get('n_propuesta'))} ({_texto(paquete.get('ventana'))} hs)"
        if paquete.get("id") not in ("", None, NO_SE_ENCONTRO):
            referencia += f" · ID {_texto(paquete.get('id'))}"
        if paquete.get("benef"):
            detalle += f" · {_texto(paquete.get('benef'))}"
        hallazgos.append(Hallazgo(LIBERACION, "Control de pagos", INCONSISTENCIA, detalle, referencia=referencia))
    avisos = getattr(getattr(resultado, "avisos", None), "revisar", [])
    hallazgos += [Hallazgo(LIBERACION, "Control de pagos", INCONSISTENCIA, aviso) for aviso in avisos]
    return hallazgos


def de_limpieza(resultado, archivo_020=""):
    """Documentos del 020 que no están en A ni P, o que no aparecen en el Histórico de controlados."""
    hallazgos = []
    for doc, tipo, estado in getattr(resultado, "omitidos_estado", []):
        hallazgos.append(Hallazgo(LIBERACION, "Limpiar pagadas", INCONSISTENCIA,
                                  f"En el 020 está en estado {_texto(estado) or '(vacío)'}, no en A ni P: no se pasa "
                                  "a pagados", referencia=f"Doc {_texto(doc)} ({_texto(tipo)})", archivo=archivo_020))
    for item in getattr(resultado, "no_encontrados", []):
        doc, tipo = (item[0], item[1]) if isinstance(item, (tuple, list)) and len(item) >= 2 else (item, "")
        referencia = f"Doc {_texto(doc)}" + (f" ({_texto(tipo)})" if _texto(tipo) else "")
        hallazgos.append(Hallazgo(LIBERACION, "Limpiar pagadas", INCONSISTENCIA,
                                  "Está en el 020 pero no en el Histórico de controlados", referencia=referencia,
                                  archivo=archivo_020))
    return hallazgos


def de_totales(totales, estados=None):
    """067 final: pagos que no están en A ni P o con un instrumento que no es transferencia ni E-Cheq."""
    estados = estados or {}
    hallazgos = []
    for pago in totales.estado_distinto:
        descripcion = estados.get(pago.estado, "")
        hallazgos.append(Hallazgo(
            LIBERACION, "Totales a pagar", INCONSISTENCIA,
            f"Estado {pago.estado}{f' ({descripcion})' if descripcion else ''}, no A ni P: no se suma · "
            f"{pago.beneficiario} · {_moneda(pago.importe)}",
            referencia=f"X1 {_texto(pago.n_x1)} · ID {_texto(pago.id)}", archivo=totales.archivo))
    for pago in totales.tipo_desconocido:
        hallazgos.append(Hallazgo(
            LIBERACION, "Totales a pagar", INCONSISTENCIA,
            f"Instrumento «{pago.nombre_instrumento or '(vacío)'}» no es transferencia ni E-Cheq: no se suma · "
            f"{_moneda(pago.importe)}", referencia=f"X1 {_texto(pago.n_x1)} · ID {_texto(pago.id)}",
            archivo=totales.archivo))
    return hallazgos
