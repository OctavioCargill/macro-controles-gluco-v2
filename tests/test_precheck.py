from datetime import datetime, timedelta
import os

import openpyxl
import pandas as pd

import precheck
from precheck import validar_precheck
from processors.ids import normalizar_columnas_id


def _libro(ruta, filas):
    libro = openpyxl.Workbook()
    hoja = libro.active
    for fila in filas:
        hoja.append(fila)
    libro.save(ruta)
    return ruta


def test_precheck_detecta_columnas_criticas(tmp_path):
    control = _libro(tmp_path / "044.xlsx", [
        ["Reporte"], [], ["Numero Doc", "Contrato", "Tipo Doc", "Fecha Pago"],
    ])
    sap090 = _libro(tmp_path / "090.xlsx", [
        ["Reporte"], [], ["Contrato"],
    ])
    reporte077 = _libro(tmp_path / "077.xlsx", [["Reporte"], ["Dato"]])
    hist = _libro(tmp_path / "controlados.xlsx", [["id_corto", "id_largo"]])
    pagados = _libro(tmp_path / "pagados.xlsx", [["id_largo", "id_corto"]])
    rutas = {
        "044": control, "090": sap090, "077": reporte077,
        "Historico de Controlados": hist, "Historico de Pagados": pagados,
    }

    filas = validar_precheck("CONTROL", rutas)
    assert all(fila["estado"] == "OK" for fila in filas)

    _libro(control, [["Reporte"], [], ["Numero Doc", "Contrato", "Tipo Doc"]])
    filas = validar_precheck("CONTROL", rutas)
    controlado = next(fila for fila in filas if fila["archivo"] == "044")
    assert controlado["estado"] == "ERROR"
    assert "Fecha Pago" in controlado["observacion"]


def test_precheck_marca_archivo_mayor_a_24_horas(tmp_path):
    control = _libro(tmp_path / "044.xlsx", [
        ["Reporte"], [], ["Numero Doc", "Contrato", "Tipo Doc", "Fecha Pago"],
    ])
    sap090 = _libro(tmp_path / "090.xlsx", [["Reporte"], [], ["Contrato"]])
    reporte077 = _libro(tmp_path / "077.xlsx", [["Reporte"], ["Dato"]])
    hist = _libro(tmp_path / "controlados.xlsx", [["id_corto", "id_largo"]])
    pagados = _libro(tmp_path / "pagados.xlsx", [["id_largo", "id_corto"]])
    rutas = {
        "044": control, "090": sap090, "077": reporte077,
        "Historico de Controlados": hist, "Historico de Pagados": pagados,
    }
    fecha_antigua = (datetime.now() - timedelta(hours=25)).timestamp()
    os.utime(reporte077, (fecha_antigua, fecha_antigua))

    filas = validar_precheck("CONTROL", rutas)
    advertencia = next(fila for fila in filas if fila["archivo"] == "077")
    assert advertencia["estado"] == "ADVERTENCIA"


def test_ids_textuales_largos_se_conservan_sin_truncar():
    id_corto = "864406583834382800202344"
    id_largo = "C0218086440658383438280020234419112026"
    historico = normalizar_columnas_id(pd.DataFrame({"id_corto": [id_corto], "id_largo": [id_largo]}))

    assert historico.loc[0, "id_corto"] == id_corto
    assert historico.loc[0, "id_largo"] == id_largo


def test_precheck_reintenta_si_onedrive_bloquea_temporalmente_el_libro(monkeypatch, tmp_path):
    libro = tmp_path / "historico.xlsx"
    libro.touch()
    lecturas = {"cantidad": 0}

    def leer_con_bloqueo_temporal(_ruta, _nombre):
        lecturas["cantidad"] += 1
        if lecturas["cantidad"] == 1:
            raise PermissionError("archivo en sincronización")
        return {"id corto", "id largo"}

    monkeypatch.setattr(precheck, "_leer_encabezados", leer_con_bloqueo_temporal)
    monkeypatch.setattr(precheck.time, "sleep", lambda _segundos: None)

    columnas = precheck._leer_encabezados_reintentando(libro, "Historico de Controlados")

    assert columnas == {"id corto", "id largo"}
    assert lecturas["cantidad"] == 2
