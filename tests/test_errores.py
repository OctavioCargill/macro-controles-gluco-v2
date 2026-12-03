"""Registro de errores e inconsistencias (datos inventados)."""

import csv
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from services import errores as E


@pytest.fixture
def registro(tmp_path, monkeypatch):
    monkeypatch.setattr(E, "APP_DATA_PATH", tmp_path / "data")
    monkeypatch.setattr(E, "APP_CONFIG_PATH", tmp_path / "config")
    monkeypatch.setattr(E, "_cache_cargado", None)
    E._anotados_hoy.clear()
    return tmp_path


def _hallazgo(detalle="Control manual: SIN MATCH 090", referencia="Doc 85001 (L#)", tipo=E.INCONSISTENCIA):
    return E.Hallazgo(E.CONTROL, "Control de liquidaciones", tipo, detalle, referencia=referencia)


def test_anotar_no_repite_en_el_dia(registro):
    assert E.anotar([_hallazgo(), _hallazgo()]) == 1
    assert E.anotar([_hallazgo()]) == 0                       # segunda corrida del mismo día
    assert E.anotar([_hallazgo(referencia="Doc 85002 (L#)")]) == 1
    lista = E.problemas()
    assert len(lista) == 2 and all(p.estado == E.PENDIENTE for p in lista)
    assert E.cantidad_pendientes() == 2
    archivos = list((registro / "data" / "registro_errores").glob("*.csv"))
    assert len(archivos) == 1                                  # un archivo por PC


def test_resolver_reabrir_y_comentar(registro):
    E.anotar([_hallazgo()])
    clave = E.problemas()[0].clave
    E.resolver([clave], "Se revisó con el 090 del día siguiente")
    problema = E.problemas()[0]
    assert problema.estado == E.RESUELTO and problema.comentario == "Se revisó con el 090 del día siguiente"
    E.reabrir([clave], "Volvió a fallar")
    assert E.problemas()[0].estado == E.PENDIENTE
    E.comentar(clave, "Consultado con tesorería")
    assert E.problemas()[0].comentario == "Consultado con tesorería"
    assert [h[1] for h in E.problemas()[0].historial] == ["Detectado", "Resuelto", "Reabierto", "Comentario"]


def _escribir(carpeta, pc, filas):
    carpeta.mkdir(parents=True, exist_ok=True)
    with (carpeta / f"{pc}.csv").open("w", encoding="utf-8", newline="") as archivo:
        escritor = csv.DictWriter(archivo, fieldnames=E.COLUMNAS)
        escritor.writeheader()
        for fila in filas:
            escritor.writerow({c: fila.get(c, "") for c in E.COLUMNAS})


def test_junta_las_pc_y_reabre_solo_errores_de_reporte(registro):
    carpeta = registro / "data" / "registro_errores"
    reporte = E.Hallazgo(E.NETTING, "Armado", E.REPORTE, "077: falta la columna Contrato")
    liquidacion = _hallazgo()
    lunes, martes, miercoles = datetime(2026, 11, 30, 9), datetime(2026, 12, 1, 9), datetime(2026, 12, 2, 9)
    base = lambda h, m, ev, usuario: {"momento": m.isoformat(), "evento": ev, "clave": h.clave, "usuario": usuario,
                                      "pc": usuario.upper(), "proceso": h.proceso, "etapa": h.etapa, "tipo": h.tipo,
                                      "referencia": h.referencia, "detalle": h.detalle}
    _escribir(carpeta, "PC_ANA", [base(reporte, lunes, E.DETECTADO, "ana"), base(liquidacion, lunes, E.DETECTADO, "ana"),
                                  base(reporte, miercoles, E.DETECTADO, "ana"),
                                  base(liquidacion, miercoles, E.DETECTADO, "ana")])
    _escribir(carpeta, "PC_LUIS", [base(reporte, martes, E.EV_RESUELTO, "luis"),
                                   base(liquidacion, martes, E.EV_RESUELTO, "luis")])
    por_clave = {p.clave: p for p in E.problemas()}
    assert por_clave[reporte.clave].estado == E.PENDIENTE         # el reporte volvió a fallar: se reabre
    assert por_clave[liquidacion.clave].estado == E.RESUELTO      # la liquidación ya revisada sigue resuelta
    assert por_clave[liquidacion.clave].dias == 2
    assert por_clave[liquidacion.clave].resuelto_por == "luis (LUIS)"


def test_si_no_se_puede_escribir_queda_para_despues(registro, monkeypatch):
    original = E._nombre_archivo
    monkeypatch.setattr(E, "carpeta_registro", lambda: registro / "no_es_carpeta.txt")
    (registro / "no_es_carpeta.txt").write_text("x")
    assert E.anotar([_hallazgo()]) == 1
    assert len(E._leer_pendientes()) == 1                           # quedó guardado en config/
    monkeypatch.setattr(E, "carpeta_registro", lambda: registro / "data" / "registro_errores")
    monkeypatch.setattr(E, "_nombre_archivo", original)
    E.anotar([_hallazgo(referencia="Doc 2")])                       # al volver a escribir se vuelcan las pendientes
    assert not E._leer_pendientes()
    assert len(E.problemas()) == 2


def test_en_segundo_plano(registro):
    E.anotar_en_segundo_plano([_hallazgo()])
    E.esperar_anotaciones()
    assert E.cantidad_pendientes() == 1


def test_exportar(registro, tmp_path):
    E.anotar([_hallazgo(), _hallazgo(referencia="Doc 2")])
    salida = E.exportar_excel(E.problemas(), tmp_path / "errores.xlsx")
    df = pd.read_excel(salida)
    assert list(df.columns[:4]) == ["ID", "Estado", "Proceso", "Etapa"] and len(df) == 2


# ------------------------------------------------------------ de cada proceso

def test_de_control():
    df = pd.DataFrame({"Numero Doc": [85001.0, 85002.0], "Tipo Doc": ["L#", "L#"], "Contrato": ["C-1", "C-2"],
                       "RESULTADO_FINAL": ["CONTROL MANUAL", "CONTROL MACRO"], "MOTIVO_CONTROL": ["SIN MATCH 090", ""]})
    hallazgos = E.de_control(df)
    assert len(hallazgos) == 1
    assert hallazgos[0].referencia == "Doc 85001 (L#)"
    assert hallazgos[0].detalle == "Control manual: SIN MATCH 090 · contrato C-1"


def test_de_validacion():
    from validacion.comparador import COINCIDE, DISTINTO, Resultado, Validacion
    validacion = Validacion("factura", "factura_85001.pdf", [
        Resultado("Total a pagar", "$ 1.000,00", DISTINTO, "$ 900,00", "dif. -10,00%"),
        Resultado("COE", "330212345678", COINCIDE, "330212345678")])
    (hallazgo,) = E.de_validacion(85001, validacion)
    assert hallazgo.etapa == "Validación Factura PDF" and hallazgo.referencia == "Doc 85001"
    assert "en la app $ 1.000,00, en la factura pdf $ 900,00" in hallazgo.detalle
    assert hallazgo.archivo == "factura_85001.pdf"


def test_de_netting_y_precheck():
    resultado = SimpleNamespace(fecha_proceso=date(2026, 12, 3),
                                avisos=SimpleNamespace(revisar=["24 hs: 2 propuesta(s) con más a descontar que a pagar"],
                                                       info=["077: 10 documentos leídos"]))
    (hallazgo,) = E.de_netting(resultado)
    assert hallazgo.referencia == "Proceso 03/12/2026" and hallazgo.tipo == E.INCONSISTENCIA
    filas = [{"archivo": "090", "estado": "ERROR", "observacion": "Faltan columnas mínimas: Contrato", "ruta": "C:/x/090.xlsx"},
             {"archivo": "077", "estado": "OK", "observacion": "", "ruta": ""}]
    (hallazgo,) = E.de_precheck("NETTING", filas)
    assert hallazgo.tipo == E.REPORTE and hallazgo.archivo == "090.xlsx"


def test_de_liberacion():
    from liberacion.motor import LIBERAR, MANUAL, NO_SE_ENCONTRO
    fila = {"estado_e1": "H"}
    resultado = SimpleNamespace(avisos=SimpleNamespace(revisar=[]), paquetes=[
        {"n_propuesta": 54630, "ventana": 24, "id": 2147200003, "control": MANUAL, "benef": "GRANOS DEMO",
         "filas": [fila], "errores": [(62099, "RT", "Devengados", "DOC NO PROPUESTO")]},
        {"n_propuesta": 54629, "ventana": 24, "id": 2147200001, "control": LIBERAR, "filas": [fila], "errores": []},
        {"n_propuesta": 54634, "ventana": 24, "id": NO_SE_ENCONTRO, "control": NO_SE_ENCONTRO, "filas": [fila],
         "errores": []},
    ])
    hallazgos = E.de_liberacion(resultado)
    assert [h.referencia for h in hallazgos] == ["Propuesta 54630 (24 hs) · ID 2147200003", "Propuesta 54634 (24 hs)"]
    assert "doc 62099 RT: Devengados DOC NO PROPUESTO" in hallazgos[0].detalle


def test_de_limpieza_y_totales(tmp_path):
    limpieza = SimpleNamespace(omitidos_estado=[(85005, "L#", "H")], no_encontrados=[(99999, "L#")])
    hallazgos = E.de_limpieza(limpieza, "C:/data/020_LIMPIAR.xlsx")
    assert [h.referencia for h in hallazgos] == ["Doc 85005 (L#)", "Doc 99999 (L#)"]
    assert hallazgos[0].archivo == "020_LIMPIAR.xlsx"

    from tests.test_totales import FILAS, _libro
    from liberacion.totales import cargar_067_final
    totales = cargar_067_final(_libro(tmp_path, FILAS))
    hallazgos = E.de_totales(totales, {"M": "Anulado", "H": "Pendiente de liberar"})
    assert [h.referencia for h in hallazgos] == ["X1 3 · ID 9002", "X1 6 · ID 9005"]
    assert hallazgos[0].detalle.startswith("Estado M (Anulado), no A ni P")


def test_de_excepcion():
    from netting.cargas import ErrorDeCarga
    assert E.de_excepcion(E.NETTING, "Armado", ErrorDeCarga("077: no tiene la columna Contrato")).tipo == E.REPORTE
    error = E.de_excepcion(E.NETTING, "Armado", ZeroDivisionError("division by zero"))
    assert error.tipo == E.ERROR_APP and error.detalle == "ZeroDivisionError: division by zero"


def test_clave_estable():
    a = _hallazgo(detalle="Control manual:  SIN MATCH 090")
    b = _hallazgo(detalle="control manual: sin match 090")
    assert a.clave == b.clave


def test_dias_distintos(registro):
    ayer = datetime.now() - timedelta(days=1)
    carpeta = registro / "data" / "registro_errores"
    h = _hallazgo()
    _escribir(carpeta, "OTRA", [{"momento": ayer.isoformat(), "evento": E.DETECTADO, "clave": h.clave,
                                 "proceso": h.proceso, "tipo": h.tipo, "referencia": h.referencia, "detalle": h.detalle}])
    E.anotar([h])
    (problema,) = E.problemas()
    assert problema.dias == 2
