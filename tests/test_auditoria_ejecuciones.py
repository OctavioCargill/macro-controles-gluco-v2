import pandas as pd
import pytest

from services import auditoria_ejecuciones as auditoria


def test_agrega_ejecuciones_y_registra_error(tmp_path, monkeypatch):
    monkeypatch.setattr(auditoria, "RUTA_AUDITORIA", tmp_path / "auditoria_ejecuciones.csv")
    monkeypatch.setattr(auditoria, "RUTA_BLOQUEO", tmp_path / ".auditoria_ejecuciones.lock")
    resultado = {"df": pd.DataFrame({"Numero Doc": [1, 2]}), "resumen": {"total": 2, "macro": 1, "manual": 1}}

    fila = auditoria.registrar_ejecucion("CONTROL", resultado, 12.5)
    assert fila["cantidad_procesada"] == 2
    with pytest.raises(RuntimeError, match="falló"):
        auditoria.ejecutar_con_auditoria("NETTING", lambda: (_ for _ in ()).throw(RuntimeError("falló")))

    registros = auditoria.cargar_ejecuciones()
    assert len(registros) == 2
    assert registros[0]["resultado"] == "OK"
    assert registros[0]["liquidaciones_controladas"] == "1"
    assert registros[1]["resultado"] == "ERROR"
    assert "RuntimeError: falló" in registros[1]["observaciones"]


def test_calculo_ahorro_respeta_duracion_real_y_piso_cero():
    filas = [
        {"modulo": "CONTROL", "duracion_segundos": "600"},
        {"modulo": "NETTING", "duracion_segundos": "1800"},
    ]
    resultado = auditoria.calcular_ahorro(filas, {"CONTROL": 45, "NETTING": 20})
    assert resultado[0]["tiempo_ahorrado"] == 35
    assert resultado[1]["tiempo_ahorrado"] == 0
