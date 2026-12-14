import logging
from pathlib import Path

import pandas as pd

from processors.ids import ids_validos, normalizar_columnas_id

# El histórico puede tener columnas de la macro y de la app que guardan lo mismo con otro nombre
# (pasa después de migrar el .xlsb de la macro): se completan entre sí para que todos los procesos
# encuentren el documento y los ID, sin importar qué columna lean.
PARES_EQUIVALENTES = (
    ("Documento", "Numero Doc"),
    ("ID LARGO", "id_largo"),
    ("ID CORTO", "id_corto"),
)


def _vacio(valor):
    if valor is None:
        return True
    if isinstance(valor, float) and valor != valor:
        return True
    return isinstance(valor, str) and valor.strip() in ("", "nan", "None")


def completar_equivalentes(df, titulos_destino=()):
    """Completa en el DataFrame las columnas equivalentes que van a existir en el histórico.

    titulos_destino: títulos que ya tiene el archivo. Solo se agrega una columna «gemela» si el archivo ya la
    tiene (no se crean columnas de la macro en un histórico que nunca las tuvo).
    """
    df = df.copy()
    destino = set(titulos_destino) | set(df.columns)
    for a, b in PARES_EQUIVALENTES:
        if a not in destino or b not in destino:
            continue
        if a not in df.columns:
            df[a] = None
        if b not in df.columns:
            df[b] = None
        df[a] = df[a].astype(object)
        df[b] = df[b].astype(object)
        for i in df.index:
            va, vb = df.at[i, a], df.at[i, b]
            if _vacio(va) and not _vacio(vb):
                df.at[i, a] = vb
            elif _vacio(vb) and not _vacio(va):
                df.at[i, b] = va
    return df


def reparar_hoja_equivalentes(hoja, titulos, fila_inicio=2):
    """En una hoja de openpyxl, completa las celdas vacías de columnas equivalentes. Devuelve cuántas completó."""
    reparadas = 0
    for a, b in PARES_EQUIVALENTES:
        if a not in titulos or b not in titulos:
            continue
        col_a, col_b = titulos.index(a) + 1, titulos.index(b) + 1
        for fila in range(fila_inicio, hoja.max_row + 1):
            ca, cb = hoja.cell(fila, col_a), hoja.cell(fila, col_b)
            if _vacio(ca.value) and not _vacio(cb.value):
                ca.value = cb.value
                reparadas += 1
            elif _vacio(cb.value) and not _vacio(ca.value):
                cb.value = ca.value
                reparadas += 1
    return reparadas


def cargar_historico(ruta_archivo):
    """Lee el histórico de controlados y deja id_largo / id_corto listos (acepta el .xlsb de la macro)."""
    return normalizar_columnas_id(_leer_historico(ruta_archivo))


def _leer_historico(ruta_archivo):
    ruta = Path(ruta_archivo)
    if ruta.suffix.lower() == ".xlsb":
        try:
            return pd.read_excel(ruta, engine="pyxlsb")
        except ImportError as exc:
            logger = logging.getLogger(__name__)
            logger.warning(
                "No se pudo importar pyxlsb para %s. Se intentará usar CSV de fallback. Detalle: %s",
                ruta,
                exc,
            )
            rutas_fallback = [
                ruta.with_name(f"{ruta.stem}_fallback.csv"),
                ruta.with_suffix(".csv"),
                ruta.with_name(f"{ruta.stem}.csv"),
            ]
            for fallback in rutas_fallback:
                if fallback.exists() and fallback.is_file():
                    logger.info("Cargando histórico desde fallback CSV: %s", fallback)
                    return pd.read_csv(fallback)
            raise ImportError(
                "No se pudo abrir el histórico .xlsb porque falta pyxlsb y no existe un CSV de fallback válido. "
                "Instale pyxlsb o incluya un archivo de respaldo CSV."
            ) from exc

    return pd.read_excel(ruta)


def filtrar_controlados(
    df,
    df_historico
):

    ids_controlados = ids_validos(df_historico["id_largo"])

    df_filtrado = df[
        ~df["id_largo"]
        .astype(str)
        .isin(ids_controlados)
    ].copy()

    eliminados = (
        len(df)
        - len(df_filtrado)
    )

    return (
        df_filtrado,
        eliminados
    )


def marcar_revisar(
    df,
    df_historico
):

    ids_cortos = ids_validos(df_historico["id_corto"])

    df["REVISAR"] = (
        df["id_corto"]
        .astype(str)
        .isin(ids_cortos)
    )

    return df
