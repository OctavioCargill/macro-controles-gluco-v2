"""Totales a pagar del 067 final (Vouchers pendientes de liberación bajado después de liberar).

Después de limpiar las pagadas con el 020 nuevo se baja otra vez el 067 desde SAP BI Launch Pad. Con ese
067 final se arma el mail «Pagos Glucovil dd/mm/aaaa» para tesorería:

    - todos los pagos tienen que estar en estado A (liberado) o P (transmitido a A9); los que están en
      otro estado (M = anulado, H, Y…) se avisan y no se suman;
    - se suma «Importe a Pagar Moneda Local» por tipo de pago según «Nombre Instrumento del Pago»:
      Transferencias o E-Cheq;
    - se guarda una copia del 067 con los renglones «Total Transferencias» y «Total E-Cheq» al pie
      (fórmulas SUMA sobre los renglones sumados), que es el adjunto del mail.
"""

import logging
import re
import shutil
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from netting.cargas import (
    ErrorDeCarga, _buscar_encabezado, _mapa_columnas, _valor, a_numero, leer_hoja, normalizar, vacio,
)

logger = logging.getLogger(__name__)

ESTADOS_PAGABLES = ("A", "P")
TRANSFERENCIA = "Transferencias"
ECHEQ = "E-Cheq"
OTRO = "Otro"
ETIQUETA_TOTAL = {TRANSFERENCIA: "Total Transferencias", ECHEQ: "Total E-Cheq"}

COLUMNAS_067_FINAL = {
    "n_x1": (["N° de X1", "Nº de X1", "N de X1"], False),
    "estado": (["Estado del X1"], True),
    "benef": (["Razon Social Beneficiario", "Razon Social Vendedor"], False),
    "vendedor": (["Razon Social Vendedor"], False),
    "nombre_instrumento": (["Nombre Instrumento del Pago"], True),
    "instrumento": (["Instrumento del Pago"], False),
    "letra": (["Letra del Instrumento de pago"], False),
    "importe": (["Importe a Pagar Moneda Local"], True),
    "id": (["ID Transaction"], False),
    "fecha_netting": (["Fecha Generacion de Netting"], False),
    "fecha_vencimiento": (["Fecha de Vencimiento"], False),
}


def tipo_de_pago(nombre_instrumento, instrumento=""):
    """«Transferencias E1» → Transferencias; «Cheque Diferido E-Check» → E-Cheq."""
    texto = f"{nombre_instrumento or ''} {instrumento or ''}".casefold().replace("-", "").replace(" ", "")
    if any(clave in texto for clave in ("echeq", "echeck", "cheque", "cheq")):
        return ECHEQ
    if "transf" in texto:
        return TRANSFERENCIA
    return OTRO


@dataclass
class Pago:
    fila_excel: int            # número de renglón en la hoja (1 = encabezado si empieza arriba)
    n_x1: object
    id: object
    beneficiario: str
    nombre_instrumento: str
    tipo: str
    estado: str
    importe: float


@dataclass
class TotalesPago:
    archivo: str
    pagos: list = field(default_factory=list)
    hoja: str = ""
    fila_encabezado: int = 1
    columnas: dict = field(default_factory=dict)          # campo → índice (0 = columna A)

    # ------------------------------------------------------------ clasificación
    @property
    def sumados(self):
        return [p for p in self.pagos if p.estado in ESTADOS_PAGABLES and p.tipo in (TRANSFERENCIA, ECHEQ)]

    @property
    def estado_distinto(self):
        """Pagos que no están en A ni P: se avisan y no se suman."""
        return [p for p in self.pagos if p.estado not in ESTADOS_PAGABLES]

    @property
    def tipo_desconocido(self):
        """Pagos en A/P con un instrumento que no es transferencia ni E-Cheq: se avisan y no se suman."""
        return [p for p in self.pagos if p.estado in ESTADOS_PAGABLES and p.tipo == OTRO]

    def de_tipo(self, tipo):
        return [p for p in self.sumados if p.tipo == tipo]

    def total(self, tipo):
        return round(sum(p.importe for p in self.de_tipo(tipo)), 2)

    @property
    def solo_transferencias(self):
        return bool(self.de_tipo(TRANSFERENCIA)) and not self.de_tipo(ECHEQ)

    @property
    def solo_echeq(self):
        return bool(self.de_tipo(ECHEQ)) and not self.de_tipo(TRANSFERENCIA)


def _texto(valor):
    valor = normalizar(valor)
    return "" if valor is None else str(valor).strip()


def cargar_067_final(ruta) -> TotalesPago:
    ruta = Path(ruta)
    nombre = ruta.name
    filas = leer_hoja(ruta)
    inicio = _buscar_encabezado(
        filas, ["Estado del X1", "Nombre Instrumento del Pago", "Importe a Pagar Moneda Local"], f"067 final ({nombre})")
    mapa = _mapa_columnas(filas[inicio], COLUMNAS_067_FINAL, f"067 final ({nombre})")
    resultado = TotalesPago(archivo=str(ruta), fila_encabezado=inicio + 1, columnas=mapa)
    for numero, fila in enumerate(filas[inicio + 1:], start=inicio + 2):
        registro = {campo: _valor(fila, indice) for campo, indice in mapa.items()}
        if all(vacio(v) for v in registro.values()):
            continue
        estado = _texto(registro.get("estado")).upper()
        if not estado and vacio(registro.get("id")) and vacio(registro.get("n_x1")):
            continue  # renglones de totales que ya tenía el archivo, pie «Data Refresh Date…»
        importe = a_numero(registro.get("importe"))
        if importe is None:
            if not estado:
                continue
            importe = 0.0
        resultado.pagos.append(Pago(
            fila_excel=numero,
            n_x1=normalizar(registro.get("n_x1")),
            id=normalizar(registro.get("id")),
            beneficiario=_texto(registro.get("benef")) or _texto(registro.get("vendedor")),
            nombre_instrumento=_texto(registro.get("nombre_instrumento")),
            tipo=tipo_de_pago(registro.get("nombre_instrumento"), registro.get("instrumento")),
            estado=estado or "(vacío)",
            importe=float(importe),
        ))
    if not resultado.pagos:
        raise ErrorDeCarga(f"067 final ({nombre}): no tiene pagos.")
    return resultado


# ---------------------------------------------------------------- Excel con totales

def _rangos(filas):
    """[2,3,4,7,8] → [(2,4),(7,8)]"""
    rangos = []
    for fila in sorted(filas):
        if rangos and fila == rangos[-1][1] + 1:
            rangos[-1] = (rangos[-1][0], fila)
        else:
            rangos.append((fila, fila))
    return rangos


def formula_suma(columna, filas):
    """=SUM(Y2:Y21,Y29:Y33) — Excel la traduce a SUMA en castellano al abrir."""
    if not filas:
        return 0
    partes = [f"{columna}{a}" if a == b else f"{columna}{a}:{columna}{b}" for a, b in _rangos(filas)]
    return "=SUM(" + ",".join(partes) + ")"


def nombre_archivo_salida(fecha_pago: date):
    # No empieza con «067» para que la app no lo tome como reporte en la próxima corrida.
    return f"Pagos Glucovil {fecha_pago:%d-%m-%Y} (067 final).xlsx"


def generar_excel(totales: TotalesPago, ruta_salida) -> Path:
    """Copia del 067 con «Total Transferencias» / «Total E-Cheq» dos renglones debajo del último pago."""
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    origen = Path(totales.archivo)
    salida = Path(ruta_salida)
    salida.parent.mkdir(parents=True, exist_ok=True)
    if origen.suffix.lower() in (".xlsx", ".xlsm"):
        libro = load_workbook(origen)
        hoja = libro.worksheets[0] if not totales.hoja else libro[totales.hoja]
    else:
        # .xlsb / .xls / .csv: se pasa a .xlsx con los mismos datos
        libro = Workbook()
        hoja = libro.active
        hoja.title = "Sheet1"
        for fila in leer_hoja(origen):
            hoja.append([v for v in fila])

    col_texto = totales.columnas.get("nombre_instrumento", 0) + 1
    col_importe = totales.columnas["importe"] + 1
    letra_importe = get_column_letter(col_importe)

    # Si el archivo ya tenía renglones de totales (se volvió a cargar uno generado por la app), se borran.
    etiquetas = {e.casefold() for e in ETIQUETA_TOTAL.values()}
    for numero in range(hoja.max_row, totales.fila_encabezado, -1):
        valor = hoja.cell(numero, col_texto).value
        if isinstance(valor, str) and valor.strip().casefold() in etiquetas:
            hoja.delete_rows(numero)

    ultima = max(p.fila_excel for p in totales.pagos)
    formato = hoja.cell(totales.pagos[0].fila_excel, col_importe).number_format
    if not formato or formato == "General":
        formato = "#,##0.00"
    negrita = Font(bold=True)
    calculados = {}                     # «Y35» → importe ya calculado (se escribe junto con la fórmula)
    fila = ultima + 2
    for tipo in (TRANSFERENCIA, ECHEQ):
        filas = [p.fila_excel for p in totales.de_tipo(tipo)]
        if not filas and tipo == ECHEQ:
            continue
        celda_texto = hoja.cell(fila, col_texto, ETIQUETA_TOTAL[tipo])
        celda_importe = hoja.cell(fila, col_importe, formula_suma(letra_importe, filas))
        celda_texto.font = negrita
        celda_importe.font = negrita
        celda_importe.number_format = formato
        calculados[f"{letra_importe}{fila}"] = totales.total(tipo)
        fila += 1
    try:
        libro.calculation.fullCalcOnLoad = True   # Excel calcula las fórmulas al abrir
    except AttributeError:  # pragma: no cover - versiones viejas de openpyxl
        pass
    indice_hoja = libro.worksheets.index(hoja)
    temporal = salida.with_name(salida.stem + ".tmp.xlsx")
    libro.save(temporal)
    _escribir_resultados(temporal, indice_hoja, calculados)
    shutil.move(str(temporal), str(salida))
    return salida


def _escribir_resultados(ruta, indice_hoja, calculados):
    """Guarda el resultado de cada SUMA junto a la fórmula.

    openpyxl escribe las fórmulas sin resultado: Excel las calcula al abrir, pero un adjunto de mail se abre en
    Vista protegida (no calcula) y la vista previa de Outlook o del celular tampoco, así que el total se veía
    vacío. Con el resultado guardado el importe se ve siempre y la fórmula sigue estando para revisarla.
    """
    if not calculados:
        return
    nombre_hoja = f"xl/worksheets/sheet{indice_hoja + 1}.xml"
    with zipfile.ZipFile(ruta) as origen:
        contenido = {item: origen.read(item.filename) for item in origen.infolist()}
    for item in contenido:
        if item.filename == nombre_hoja:
            xml = contenido[item].decode("utf-8")
            for celda, valor in calculados.items():
                patron = re.compile(rf'(<c r="{celda}"[^>]*>\s*<f>[^<]*</f>)\s*(?:<v\s*/>|<v>[^<]*</v>)?')
                xml, cambios = patron.subn(lambda m: f"{m.group(1)}<v>{valor!r}</v>", xml, count=1)
                if not cambios:
                    logger.warning("No se encontró la celda %s para guardar el total calculado.", celda)
            contenido[item] = xml.encode("utf-8")
    with zipfile.ZipFile(ruta, "w", zipfile.ZIP_DEFLATED) as destino:
        for item, datos in contenido.items():
            destino.writestr(item, datos)


# ---------------------------------------------------------------- mail

def proximo_dia_habil(desde: date = None):
    dia = (desde or date.today()) + timedelta(days=1)
    while dia.weekday() >= 5:
        dia += timedelta(days=1)
    return dia


def moneda(valor):
    texto = f"{float(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"${texto}"


def saludo(ahora: datetime = None):
    return "Buenos días," if (ahora or datetime.now()).hour < 13 else "Buenas tardes,"


def asunto_mail(plantilla, fecha_pago: date):
    plantilla = plantilla or "Pagos Glucovil {fecha}"
    return plantilla.replace("{fecha}", fecha_pago.strftime("%d/%m/%Y"))


def cuerpo_mail(totales: TotalesPago, ahora: datetime = None):
    """(texto, html) del mail con el formato que usa el equipo."""
    lineas = []
    if totales.de_tipo(TRANSFERENCIA) or not totales.de_tipo(ECHEQ):
        lineas.append(("Total a pagar por transferencia ", moneda(totales.total(TRANSFERENCIA))))
    if totales.de_tipo(ECHEQ):
        lineas.append(("Total a pagar por E-Cheq ", moneda(totales.total(ECHEQ))))
    inicio = saludo(ahora)
    cierre = ["Cualquier consulta a disposición.", "Gracias", "Saludos!!"]
    texto = "\n".join([inicio] + [a + b for a, b in lineas]) + "\n\n" + "\n\n".join(cierre) + "\n"
    estilo = 'style="font-family:Arial,sans-serif;font-size:11pt;margin:0"'
    html = [f"<p {estilo}>{inicio}<br>"]
    html.append("<br>".join(f"{a}<b>{b}</b>" for a, b in lineas))
    html.append("</p>")
    for parrafo in cierre:
        html.append(f"<p {estilo}>&nbsp;</p><p {estilo}>{parrafo}</p>")
    html.append(f"<p {estilo}>&nbsp;</p>")
    return texto, "".join(html)
