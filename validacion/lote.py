"""Lectura indexada y asignación de capturas/facturas a liquidaciones."""

import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from services.auditoria import APP_DATA_PATH
from validacion import normalizar as N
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
