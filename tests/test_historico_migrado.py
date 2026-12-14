"""Histórico de controlados migrado de la macro: renglones viejos con «Documento» / «ID LARGO» / «ID CORTO» y
renglones nuevos de la app con «Numero Doc» / «id_largo» / «id_corto» en la misma hoja (datos inventados)."""

from datetime import date, datetime
from pathlib import Path

import openpyxl
import pandas as pd

from gui.pantalla_inicio import PantallaLimpieza
from liberacion.limpieza import limpiar_pagadas
from netting import cargas
from processors.historico import cargar_historico, completar_equivalentes
from tests.test_liberacion import ENC_020, _xlsx, f020

# Las columnas que Netting exige van al final y vacías (no hacen a la prueba)
OBLIGATORIAS_NETTING = ["Descripcion de la liquidacion", "Corredor", "Nombre Corredor", "Vendedor", "Nombre Vendedor",
                        "AB Beneficiario del Pago", "Nombre Beneficiario del Pago", "AB Beneficiario de Cesion",
                        "Nombre Beneficiario de Cesion"]
TITULOS = ["Documento", "Tipo Doc", "Contrato", "Total a Pagar", "Fecha Pago", "ID CORTO", "ID LARGO",
           "Numero Doc", "id_corto", "id_largo", "Numero de CAE COE Factura", "Numero documento fiscal",
           *OBLIGATORIAS_NETTING]


def _historico(tmp_path):
    filas = [
        # de la macro: ID CORTO con los últimos dígitos cambiados (la macro lo armaba como número)
        [128, "H7", "C-1", -100.0, datetime(2024, 3, 6), "331006442467331030384640",
         "H712833100644246733100644246706032024", None, None, None, None, None],
        # de la app, agregado después de migrar: «Documento» vacío
        [None, "L#", "C-2", 500.0, datetime(2026, 12, 15), None, None,
         66384, "330133126318330133126318", "L#6638433013312631833013312631815122026", 330133126318, 330133126318],
        [None, "L#", "C-2", 500.0, datetime(2026, 12, 15), None, None,
         66384, "330133126318330133126318", "L#6638433013312631833013312631815122026", 330133126318, 330133126318],
        [None, "C0", "C-3", 50.0, datetime(2026, 12, 15), None, None,
         2254, "86496617109514200002996", "C022548649661710951420000299615122026", 86496617109514, 200002996],
    ]
    return Path(_xlsx(tmp_path / "Historico_Documentos_Controlados.xlsx", TITULOS, filas, hoja="Historico_Controlados"))


def test_netting_ve_los_renglones_de_la_macro_y_de_la_app(tmp_path):
    lectura = cargas.cargar_historico(_historico(tmp_path))
    assert [(f["doc"], f["tipo_doc"]) for f in lectura.filas] == [(128, "H7"), (66384, "L#"), (66384, "L#"), (2254, "C0")]
    assert lectura.filas[0]["id_largo"] == "H712833100644246733100644246706032024"
    assert lectura.filas[1]["id_largo"] == "L#6638433013312631833013312631815122026"
    assert lectura.avisos == []


def test_controlar_arma_bien_los_ids(tmp_path):
    df = cargar_historico(_historico(tmp_path))
    assert df["id_largo"].tolist() == [
        "H712833100644246733100644246706032024",
        "L#6638433013312631833013312631815122026",
        "L#6638433013312631833013312631815122026",
        "C022548649661710951420000299615122026",
    ]
    # el ID corto de la macro se toma del ID largo (que es texto y está bien)
    assert df["id_corto"].tolist()[0] == "331006442467331006442467"
    assert df["id_corto"].tolist()[3] == "86496617109514200002996"


def test_limpieza_encuentra_documentos_de_ambas_columnas(tmp_path):
    ruta_hist = _historico(tmp_path)
    ruta_020 = _xlsx(tmp_path / "020.xlsx", ENC_020, [f020(70, 128, "H7", 1.0, estado="A"),
                                                      f020(71, 66384, "L#", 1.0, estado="A")])
    previa = limpiar_pagadas(ruta_020, ruta_hist, tmp_path / "pag.xlsx", date(2026, 12, 14), date(2026, 12, 16),
                             simular=True)
    assert sorted((d[0], d[1]) for d in previa.documentos) == [(128, "H7"), (66384, "L#")]
    assert previa.filas_movidas == 3
    assert previa.no_encontrados == []


def test_al_guardar_se_completan_documento_e_ids_y_se_repara_lo_anterior(tmp_path):
    ruta = _historico(tmp_path)
    nuevo = pd.DataFrame([{"Numero Doc": 2255, "Tipo Doc": "C0", "Contrato": "C-4", "Total a Pagar": 60.0,
                           "Fecha Pago": datetime(2026, 12, 15), "id_corto": "86496617750648200002997",
                           "id_largo": "C022558649661775064820000299715122026", "CONTROLADO": True}])
    ok, metodo = PantallaLimpieza._escribir_historico_xlsx(PantallaLimpieza, nuevo, ruta)
    assert ok and metodo == "openpyxl"
    hoja = openpyxl.load_workbook(ruta)["Historico_Controlados"]
    titulos = [c.value for c in hoja[1]]
    col = {t: titulos.index(t) + 1 for t in ("Documento", "Numero Doc", "ID LARGO", "id_largo", "ID CORTO")}
    documentos = [hoja.cell(f, col["Documento"]).value for f in range(2, hoja.max_row + 1)]
    numeros = [hoja.cell(f, col["Numero Doc"]).value for f in range(2, hoja.max_row + 1)]
    assert documentos == [128, 66384, 66384, 2254, 2255]          # la primera columna queda completa
    assert numeros == [128, 66384, 66384, 2254, 2255]
    assert hoja.cell(6, col["ID LARGO"]).value == "C022558649661775064820000299715122026"
    assert hoja.cell(2, col["id_largo"]).value == "H712833100644246733100644246706032024"
    assert len(cargas.cargar_historico(ruta).filas) == 5


def test_historico_solo_de_la_app_no_suma_columnas_de_la_macro():
    df = pd.DataFrame([{"Numero Doc": 1, "Tipo Doc": "L#", "id_largo": "L#1x", "id_corto": "x"}])
    completo = completar_equivalentes(df, ["Numero Doc", "Tipo Doc", "id_largo", "id_corto"])
    assert list(completo.columns) == ["Numero Doc", "Tipo Doc", "id_largo", "id_corto"]
