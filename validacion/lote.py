"""Lectura indexada y asignación de capturas/facturas a liquidaciones."""

import json
import logging
import os
import re
import shutil
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd

from services.auditoria import APP_DATA_PATH
from validacion import normalizar as N
from validacion.comparador import DISTINTO, NO_SE_VE, REVISAR
from validacion.lectura import Renglon, leer_imagen, leer_pdf

logger = logging.getLogger(__name__)

EXTENSIONES_IMAGEN = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}
COE_COLUMNAS = (
    "Nro_Legal", "Nro. Legal", "Numero documento fiscal", "Numero de CAE COE Factura",
    "Nro. Legal (COE)", "Nro Legal", "COE",
)
DOC_COLUMNAS = ("Numero Doc", "Nro. Doc. Interno")
COE_ETIQUETAS = ("nro legal", "numero legal", "numero de cae coe factura", "coe")
DOC_ETIQUETAS = ("nro doc interno", "numero doc", "doc interno", "nro documento")

# Archivos ya usados: se mueven a data/validacion/procesados/AAAA-MM-DD para que la carpeta no se llene.
CARPETA_PROCESADOS = "procesados"
DIAS_SIN_ASIGNAR = 7            # un archivo que nunca se pudo asignar se archiva a los 7 días de llegar

# Datos que tienen que verse en la factura para decir «Coincide» (el resto es opcional en el PDF)
CLAVES_FACTURA = ("Total a pagar", "Nro. Legal (COE)")

# Estados del resumen
COINCIDE_TODO = "Coincide"
FALTA = "Falta"
A_REVISAR = "A revisar"


def carpeta_validacion():
    return Path(APP_DATA_PATH) / "validacion"


@dataclass
class ArchivoLote:
    ruta: Path
    tipo: str
    renglones: list


@dataclass
class DuplicadoLote:
    numero_doc: str
    tipo: str
    conservado: Path
    reemplazado: Path


class IndiceLecturas:
    """Conserva el resultado de OCR/extracción mientras no cambie el archivo."""

    def __init__(self, carpeta=None):
        self.carpeta = Path(carpeta or carpeta_validacion())
        self.ruta = self.carpeta / ".indice.json"
        self._datos = self._cargar()

    def _cargar(self):
        try:
            datos = json.loads(self.ruta.read_text(encoding="utf-8"))
            if not isinstance(datos, dict):
                raise ValueError("El índice no contiene un objeto JSON.")
            return datos
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError, ValueError):
            logger.warning("No se pudo leer el índice de validación %s; se volverán a leer los archivos.",
                           self.ruta, exc_info=True)
            return {}

    @staticmethod
    def _clave(ruta):
        stat = ruta.stat()
        return f"{ruta.name}|{stat.st_size}|{stat.st_mtime_ns}"

    def leer(self, ruta):
        ruta = Path(ruta)
        clave = self._clave(ruta)
        if clave in self._datos:
            return [Renglon(**renglon) for renglon in self._datos[clave]]

        extension = ruta.suffix.lower()
        if extension == ".pdf":
            renglones = leer_pdf(ruta)
        elif extension in EXTENSIONES_IMAGEN:
            renglones = leer_imagen(ruta)
        else:
            raise ValueError(f"Tipo de archivo no admitido: {ruta.name}")

        self._datos[clave] = [
            {
                "texto": str(renglon.texto),
                "x0": float(renglon.x0),
                "y0": float(renglon.y0),
                "x1": float(renglon.x1),
                "y1": float(renglon.y1),
                "confianza": float(renglon.confianza),
                "pagina": int(renglon.pagina),
            }
            for renglon in renglones
        ]
        self._guardar()
        return renglones

    def _guardar(self):
        self.carpeta.mkdir(parents=True, exist_ok=True)
        temporal = self.ruta.with_name(f"{self.ruta.name}.{os.getpid()}.tmp")
        temporal.write_text(json.dumps(self._datos, ensure_ascii=False), encoding="utf-8")
        temporal.replace(self.ruta)


class RegistroAsignaciones:
    """Recuerda a qué liquidación se asignó cada archivo (automática o manualmente).

    Sirve para dos cosas: que una asignación manual no se pierda al volver a procesar, y saber que un archivo
    ya se usó con una liquidación que salió de los reportes (y entonces se puede archivar).
    """

    def __init__(self, carpeta=None):
        self.carpeta = Path(carpeta or carpeta_validacion())
        self.ruta = self.carpeta / ".asignaciones.json"
        try:
            datos = json.loads(self.ruta.read_text(encoding="utf-8"))
            self._datos = datos if isinstance(datos, dict) else {}
        except FileNotFoundError:
            self._datos = {}
        except (OSError, ValueError):
            logger.warning("No se pudo leer %s; se empieza de cero.", self.ruta, exc_info=True)
            self._datos = {}
        self._cambios = False

    @staticmethod
    def _clave(ruta):
        try:
            return IndiceLecturas._clave(Path(ruta))
        except OSError:
            return None

    def doc_de(self, ruta):
        clave = self._clave(ruta)
        return self._datos.get(clave, {}).get("doc") if clave else None

    def ultima_vez(self, ruta):
        """Último día en que el archivo se asignó a su liquidación (None si nunca)."""
        clave = self._clave(ruta)
        texto = self._datos.get(clave, {}).get("fecha") if clave else None
        try:
            return date.fromisoformat(texto) if texto else None
        except ValueError:
            return None

    def recordar(self, ruta, numero_doc, manual=False):
        clave = self._clave(ruta)
        if not clave:
            return
        anterior = self._datos.get(clave, {})
        if (anterior.get("doc") == str(numero_doc) and (anterior.get("manual") or not manual)
                and anterior.get("fecha") == date.today().isoformat()):
            return
        self._datos[clave] = {"doc": str(numero_doc), "manual": bool(manual or anterior.get("manual")),
                              "fecha": date.today().isoformat()}
        self._cambios = True

    def manuales(self, rutas):
        """{ruta: doc} de los archivos que alguien asignó a mano antes."""
        resultado = {}
        for ruta in rutas:
            clave = self._clave(ruta)
            dato = self._datos.get(clave, {}) if clave else {}
            if dato.get("manual"):
                resultado[str(ruta)] = dato["doc"]
        return resultado

    def guardar(self):
        if not self._cambios:
            return
        try:
            self.carpeta.mkdir(parents=True, exist_ok=True)
            temporal = self.ruta.with_name(f"{self.ruta.name}.{os.getpid()}.tmp")
            temporal.write_text(json.dumps(self._datos, ensure_ascii=False, indent=1), encoding="utf-8")
            temporal.replace(self.ruta)
            self._cambios = False
        except OSError:
            logger.warning("No se pudo guardar %s", self.ruta, exc_info=True)


def dias_en_carpeta(ruta, ahora=None):
    """Días desde que el archivo llegó a la carpeta (en Windows, la fecha de creación de la copia)."""
    estado = Path(ruta).stat()
    llegada = max(estado.st_mtime, getattr(estado, "st_birthtime", 0) or estado.st_ctime)
    return ((ahora or time.time()) - llegada) / 86400


def elegir_para_archivar(sin_asignar, registro, documentos_actuales, dias=DIAS_SIN_ASIGNAR, ahora=None):
    """Archivos «sin asignar» que conviene sacar de la carpeta.

    - ya se habían usado (otro día) con una liquidación que no está más en los reportes (ya se controló y
      salió), o
    - nunca se pudieron asignar y llevan más de `dias` días en la carpeta.
    Devuelve (para_archivar [(archivo, motivo)], quedan [archivo]).
    """
    documentos_actuales = {str(d) for d in documentos_actuales}
    para_archivar, quedan = [], []
    for archivo in sin_asignar:
        try:
            previo = registro.doc_de(archivo.ruta)
            antiguedad = dias_en_carpeta(archivo.ruta, ahora)
        except OSError:
            quedan.append(archivo)
            continue
        usado_antes = (registro.ultima_vez(archivo.ruta) or date.today()) < date.today()
        if previo and previo not in documentos_actuales and usado_antes:
            para_archivar.append((archivo, f"ya usado con la liquidación {previo}, que no está en los reportes"))
        elif not previo and antiguedad > dias:
            para_archivar.append((archivo, f"sin asignar hace más de {dias} días"))
        else:
            quedan.append(archivo)
    return para_archivar, quedan


def archivar(rutas, carpeta=None, dia=None, subcarpeta=""):
    """Mueve los archivos a procesados/AAAA-MM-DD[/subcarpeta]. Devuelve las rutas nuevas."""
    destino = Path(carpeta or carpeta_validacion()) / CARPETA_PROCESADOS / (dia or date.today()).isoformat()
    if subcarpeta:
        destino = destino / subcarpeta
    movidos = []
    for ruta in rutas:
        ruta = Path(ruta)
        try:
            destino.mkdir(parents=True, exist_ok=True)
            nuevo = destino / ruta.name
            numero = 2
            while nuevo.exists():
                nuevo = destino / f"{ruta.stem} ({numero}){ruta.suffix}"
                numero += 1
            shutil.move(str(ruta), str(nuevo))
            movidos.append(nuevo)
        except OSError:
            logger.warning("No se pudo archivar %s", ruta, exc_info=True)
    return movidos


def estado_validacion(validacion, origen):
    """Texto del resumen para una captura o factura ya comparada.

    «Coincide» solo si se vieron los datos que importan: en la captura, los cuatro campos; en la factura, el
    total y el COE. Si alguno no se vio, «Coincide (N no se ven)» o «Coincide (no se ve el total)».
    """
    if validacion is None:
        return FALTA
    distintos = validacion.cantidad(DISTINTO)
    if distintos:
        return f"{distintos} distinto{'s' if distintos > 1 else ''}"
    no_vistos = [r.titulo for r in validacion.resultados if r.estado == NO_SE_VE]
    if origen == "factura":
        no_vistos = [t for t in no_vistos if t in CLAVES_FACTURA]
        if no_vistos:
            nombres = {"Total a pagar": "el total", "Nro. Legal (COE)": "el COE"}
            return f"Coincide (no se ve {' ni '.join(nombres.get(t, t) for t in no_vistos)})"
        if validacion.cantidad(REVISAR):
            return A_REVISAR
        return COINCIDE_TODO
    if no_vistos:
        return f"Coincide ({len(no_vistos)} no se ve{'n' if len(no_vistos) > 1 else ''})"
    return COINCIDE_TODO


def clasificar(captura, factura):
    """«ok», «diferencias», «incompleta» o «pendiente» para una liquidación según sus dos estados."""
    if any(e not in (FALTA, COINCIDE_TODO, A_REVISAR) and not e.startswith("Coincide") for e in (captura, factura)):
        return "diferencias"
    if captura == factura == COINCIDE_TODO:
        return "ok"
    if FALTA in (captura, factura) and all(e in (FALTA, COINCIDE_TODO) for e in (captura, factura)):
        return "pendiente"
    return "incompleta"


def _texto_columna(fila, columnas):
    for columna in columnas:
        if columna not in fila.index:
            continue
        valor = fila.get(columna)
        if pd.isna(valor):
            continue
        texto = str(valor).strip()
        if texto and texto.lower() not in ("nan", "none"):
            return texto
    return ""


def _codigo(valor):
    return N.codigo(valor, ocr=True) if valor else ""


def _indice_documentos(df):
    documentos = {}
    coes = {}
    internos = {}
    if "Numero Doc" not in df.columns:
        return documentos, coes, internos

    for _, fila in df.iterrows():
        numero_doc = _texto_columna(fila, DOC_COLUMNAS)
        if not numero_doc:
            continue
        documentos.setdefault(numero_doc, fila)
        coe = _codigo(_texto_columna(fila, COE_COLUMNAS))
        codigo_doc = _codigo(numero_doc)
        if coe:
            coes.setdefault(coe, set()).add(numero_doc)
        if codigo_doc:
            internos.setdefault(codigo_doc, set()).add(numero_doc)
    return documentos, coes, internos


def _candidatos_codigo(texto):
    tokens = re.findall(r"[A-Za-z0-9]+", str(texto or ""))
    candidatos = set()
    for token in tokens:
        normalizado = _codigo(token)
        if normalizado:
            candidatos.add(normalizado)
    for inicio in range(len(tokens)):
        for cantidad in range(2, min(5, len(tokens) - inicio + 1)):
            normalizado = _codigo("".join(tokens[inicio:inicio + cantidad]))
            if normalizado:
                candidatos.add(normalizado)
    normalizado = _codigo(texto)
    if normalizado:
        candidatos.add(normalizado)
    return candidatos


def _codigos_leidos(renglones):
    return set().union(*(_candidatos_codigo(renglon.texto) for renglon in renglones)) if renglones else set()


def _buscar_codigo_leido(renglones, codigos, etiquetas=()):
    if not codigos:
        return set()
    etiquetas = tuple(N.texto(etiqueta) for etiqueta in etiquetas)
    candidatos_etiquetados = set()
    for indice, renglon in enumerate(renglones):
        if not any(etiqueta in N.texto(renglon.texto) for etiqueta in etiquetas):
            continue
        for vecino in renglones[indice:indice + 3]:
            candidatos_etiquetados.update(_candidatos_codigo(vecino.texto))
    encontrados = {codigo for codigo in codigos if codigo in candidatos_etiquetados}
    if encontrados:
        return encontrados
    leidos = _codigos_leidos(renglones)
    return {codigo for codigo in codigos if codigo in leidos}


def _resolver_unico(codigos_encontrados, indice):
    documentos = set()
    for codigo in codigos_encontrados:
        documentos.update(indice.get(codigo, ()))
    return next(iter(documentos)) if len(documentos) == 1 else None


def _resolver_por_nombre(ruta, indice_coe):
    nombre = _codigo(ruta.stem)
    if not nombre:
        return None
    encontrados = {coe for coe in indice_coe if coe in nombre}
    return _resolver_unico(encontrados, indice_coe)


def _resolver_archivo(archivo, indice_coe, indice_doc):
    encontrados = _buscar_codigo_leido(archivo.renglones, indice_coe, COE_ETIQUETAS)
    numero_doc = _resolver_unico(encontrados, indice_coe)
    if numero_doc:
        return numero_doc

    numero_doc = _resolver_por_nombre(archivo.ruta, indice_coe)
    if numero_doc:
        return numero_doc

    encontrados = _buscar_codigo_leido(archivo.renglones, indice_doc, DOC_ETIQUETAS)
    return _resolver_unico(encontrados, indice_doc)


def asignar_archivos(archivos, df, asignaciones_manuales=None):
    """Devuelve archivos por documento/tipo, no asignados y duplicados reemplazados."""
    documentos, indice_coe, indice_doc = _indice_documentos(df)
    asignaciones_manuales = asignaciones_manuales or {}
    asignados = {}
    sin_asignar = []
    duplicados = []

    for archivo in archivos:
        numero_doc = asignaciones_manuales.get(str(archivo.ruta))
        if numero_doc not in documentos:
            numero_doc = _resolver_archivo(archivo, indice_coe, indice_doc)
        if not numero_doc:
            sin_asignar.append(archivo)
            continue

        por_tipo = asignados.setdefault(numero_doc, {})
        existente = por_tipo.get(archivo.tipo)
        if existente is None:
            por_tipo[archivo.tipo] = archivo
            continue
        try:
            archivo_es_mas_nuevo = archivo.ruta.stat().st_mtime_ns >= existente.ruta.stat().st_mtime_ns
        except OSError:
            archivo_es_mas_nuevo = False
        if archivo_es_mas_nuevo:
            por_tipo[archivo.tipo] = archivo
            conservado, reemplazado = archivo.ruta, existente.ruta
        else:
            conservado, reemplazado = existente.ruta, archivo.ruta
        duplicados.append(DuplicadoLote(numero_doc, archivo.tipo, conservado, reemplazado))

    return documentos, asignados, sin_asignar, duplicados
