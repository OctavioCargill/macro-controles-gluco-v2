"""Asignación e índice de lecturas del lote con archivos sintéticos."""

import os
from pathlib import Path

import numpy as np
import pandas as pd
from PIL import Image, ImageDraw
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from validacion import lote
from validacion.lectura import Renglon
from gui.validacion_detalle import ValidacionDetalleMixin, construir_registros_retenciones_percepciones
from gui.validacion_lote import dataframe_liquidaciones_visibles


def _archivos_sinteticos(carpeta):
    carpeta.mkdir(parents=True, exist_ok=True)
    imagen = carpeta / "captura.png"
    lienzo = Image.new("RGB", (600, 80), "white")
    dibujo = ImageDraw.Draw(lienzo)
    dibujo.text((10, 10), "Nro. Legal (COE): 340000000501", fill="black")
    lienzo.save(imagen)
    pdf = carpeta / "factura.pdf"
    writer = PdfWriter()
    pagina = writer.add_blank_page(width=300, height=100)
    contenido = DecodedStreamObject()
    contenido.set_data(b"BT /F1 12 Tf 10 50 Td (Nro. Legal \\(COE\\): 340000000502) Tj ET")
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    font_ref = writer._add_object(font)
    fuentes = DictionaryObject({NameObject("/F1"): font_ref})
    recursos = DictionaryObject({NameObject("/Font"): fuentes})
    pagina[NameObject("/Resources")] = recursos
    pagina[NameObject("/Contents")] = writer._add_object(contenido)
    with pdf.open("wb") as archivo:
        writer.write(archivo)
    return imagen, pdf


def _df():
    return pd.DataFrame([
        {"Numero Doc": "501", "Nro_Legal": "340000000501", "Nombre Beneficiario del Pago": "Beneficiario Demo"},
        {"Numero Doc": "502", "Nro_Legal": "340000000502", "Nombre Beneficiario del Pago": "Otro Demo"},
        {"Numero Doc": "503", "Nro_Legal": "340000000503", "Nombre Beneficiario del Pago": "Sin archivos"},
    ])


def _archivo(ruta, tipo, texto):
    return lote.ArchivoLote(Path(ruta), tipo, [Renglon(texto)])


def test_asigna_por_coe_leido(tmp_path):
    imagen, _ = _archivos_sinteticos(tmp_path)
    archivo = _archivo(imagen, "captura", "Nro. Legal (COE): 3400000005O1")
    _, asignados, sin_asignar, _ = lote.asignar_archivos([archivo], _df())
    assert list(asignados) == ["501"]
    assert asignados["501"]["captura"] is archivo
    assert sin_asignar == []


def test_asigna_por_coe_en_nombre(tmp_path):
    carpeta = tmp_path / "archivos"
    imagen, _ = _archivos_sinteticos(carpeta)
    imagen.rename(carpeta / "captura_340000000502.png")
    archivo = _archivo(carpeta / "captura_340000000502.png", "captura", "sin códigos")
    _, asignados, sin_asignar, _ = lote.asignar_archivos([archivo], _df())
    assert list(asignados) == ["502"]
    assert sin_asignar == []


def test_asigna_por_numero_doc_leido(tmp_path):
    imagen, _ = _archivos_sinteticos(tmp_path)
    archivo = _archivo(imagen, "captura", "Nro. Doc. Interno: 502")
    _, asignados, sin_asignar, _ = lote.asignar_archivos([archivo], _df())
    assert list(asignados) == ["502"]
    assert sin_asignar == []


def test_prioriza_coe_sobre_numero_doc(tmp_path):
    imagen, _ = _archivos_sinteticos(tmp_path)
    archivo = lote.ArchivoLote(
        imagen,
        "captura",
        [Renglon("Nro. Legal: 340000000501"), Renglon("Nro. Doc. Interno: 502")],
    )
    _, asignados, _, _ = lote.asignar_archivos([archivo], _df())
    assert asignados["501"]["captura"] is archivo


def test_prioriza_coe_en_nombre_sobre_numero_doc(tmp_path):
    carpeta = tmp_path / "archivos"
    imagen, _ = _archivos_sinteticos(carpeta)
    imagen.rename(carpeta / "captura_340000000501.png")
    archivo = _archivo(carpeta / "captura_340000000501.png", "captura", "Nro. Doc. Interno: 502")
    _, asignados, _, _ = lote.asignar_archivos([archivo], _df())
    assert asignados["501"]["captura"] is archivo


def test_archivo_sin_asignar_y_liquidacion_sin_archivos(tmp_path):
    imagen, _ = _archivos_sinteticos(tmp_path)
    archivo = _archivo(imagen, "captura", "Documento 999999")
    documentos, asignados, sin_asignar, _ = lote.asignar_archivos([archivo], _df())
    assert "503" in documentos
    assert asignados == {}
    assert sin_asignar == [archivo]


def test_duplicados_conservan_el_mas_nuevo(tmp_path):
    carpeta = tmp_path / "archivos"
    carpeta.mkdir()
    anterior = carpeta / "captura_vieja_340000000501.png"
    posterior = carpeta / "captura_nueva_340000000501.png"
    Image.new("RGB", (20, 20), "white").save(anterior)
    Image.new("RGB", (20, 20), "white").save(posterior)
    os.utime(anterior, (100, 100))
    os.utime(posterior, (200, 200))
    archivos = [
        _archivo(anterior, "captura", "sin código"),
        _archivo(posterior, "captura", "sin código"),
    ]
    _, asignados, sin_asignar, duplicados = lote.asignar_archivos(archivos, _df())
    assert asignados["501"]["captura"].ruta == posterior
    assert sin_asignar == []
    assert len(duplicados) == 1
    assert duplicados[0].conservado == posterior
    assert duplicados[0].reemplazado == anterior


def test_indice_no_vuelve_a_leer_archivo(tmp_path, monkeypatch):
    imagen, _ = _archivos_sinteticos(tmp_path)
    llamadas = []

    def leer(ruta):
        llamadas.append(Path(ruta))
        return [Renglon(
            "COE: 340000000501", x0=np.float32(0.5), y0=np.float32(1.5),
            x1=np.float32(2.5), y1=np.float32(3.5), confianza=np.float32(0.9), pagina=1,
        )]

    monkeypatch.setattr(lote, "leer_imagen", leer)
    primero = lote.IndiceLecturas(tmp_path)
    assert primero.leer(imagen)[0].texto == "COE: 340000000501"
    segundo = lote.IndiceLecturas(tmp_path)
    assert segundo.leer(imagen)[0].texto == "COE: 340000000501"
    assert segundo.leer(imagen)[0].x0 == 0.5
    assert llamadas == [imagen]
    assert (tmp_path / ".indice.json").exists()


def test_indice_lee_pdf_sintetico(tmp_path):
    _, pdf = _archivos_sinteticos(tmp_path)
    renglones = lote.IndiceLecturas(tmp_path).leer(pdf)
    assert "340000000502" in " ".join(renglon.texto for renglon in renglones)
    archivo = lote.ArchivoLote(pdf, "factura", renglones)
    _, asignados, sin_asignar, _ = lote.asignar_archivos([archivo], _df())
    assert asignados["502"]["factura"] is archivo
    assert sin_asignar == []


def test_campos_del_lote_reutilizan_los_cuatro_campos_de_captura():
    class Detalle(ValidacionDetalleMixin):
        def __init__(self):
            self.df_original = pd.DataFrame([{
                "Numero Doc": "501",
                "Nro_Legal": "340000000501",
                "Contrato": "904000001A",
                "Fecha Pago": pd.Timestamp("2026-11-10"),
                "Total a Pagar": 1000,
            }])
            self._campos_validacion = {}

    detalle = Detalle()
    campos = detalle._preparar_campos_lote("501")
    assert [campo.titulo for campo in campos["captura"]] == [
        "Contrato", "Nro. Legal (COE)", "Fecha de Pago", "Nro. Doc. Interno",
    ]


def test_armado_de_impuestos_del_detalle_conserva_datos():
    df = pd.DataFrame([{
        "Producto": "RIB",
        "Descripcion de Producto": "Retención IIBB Buenos Aires",
        "Base Imponible": 100000,
        "Alícuota": 1.5,
        "Importe Fiscal": 1500,
    }])
    registros = construir_registros_retenciones_percepciones(df)
    assert registros == [{
        "Tipo": "Retención",
        "Concepto": "Retención IIBB Buenos Aires",
        "Base de cálculo": "100000",
        "Alícuota (%)": "1.5",
        "Importe": "$ 1.500,00",
        "Código": "RIB",
    }]


def test_lote_se_limita_a_liquidaciones_visibles_tras_filtrar():
    df_original = pd.DataFrame([
        {"Numero Doc": "501", "Nro_Legal": "340000000501", "Fila": 1},
        {"Numero Doc": "501", "Nro_Legal": "340000000501", "Fila": 2},
        {"Numero Doc": "502", "Nro_Legal": "340000000502", "Fila": 3},
    ])
    df_visible = pd.DataFrame([{"Numero Doc": "501"}])
    resultado = dataframe_liquidaciones_visibles(df_original, df_visible)
    assert resultado["Numero Doc"].tolist() == ["501", "501"]
    assert resultado["Fila"].tolist() == [1, 2]
