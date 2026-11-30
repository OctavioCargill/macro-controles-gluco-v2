"""Totales a pagar del 067 final y armado del mail (datos inventados)."""

from datetime import date, datetime
from email import policy
from email.parser import BytesParser

import pytest
from openpyxl import Workbook, load_workbook

from liberacion import correo
from liberacion.totales import (
    ECHEQ, TRANSFERENCIA, asunto_mail, cargar_067_final, cuerpo_mail, formula_suma, generar_excel,
    nombre_archivo_salida, proximo_dia_habil, tipo_de_pago,
)
from services.auditoria import buscar_reporte

ENCABEZADO = ["Fecha Generacion de Netting", "Tipo de Documento X1", "N° de X1", "Estado del X1",
              "Razon Social Vendedor", "Razon Social Beneficiario", "Instrumento del Pago",
              "Nombre Instrumento del Pago", "Letra del Instrumento de pago", "Importe a Pagar Moneda Local",
              "ID Transaction"]


def _fila(x1, estado, instrumento, importe, id_pago, letra="K"):
    codigo = "Q" if "Check" in instrumento else "D"
    return [datetime(2026, 11, 18), "X1", x1, estado, f"PRODUCTOR DEMO {x1}", None, codigo, instrumento, letra,
            importe, id_pago]


def _libro(tmp_path, filas, nombre="067_FINAL_DEMO.xlsx"):
    libro = Workbook()
    hoja = libro.active
    hoja.append(ENCABEZADO)
    for fila in filas:
        hoja.append(fila)
    hoja.append([])
    hoja.append(["Data Refresh Date: 18/11/2026"])
    ruta = tmp_path / nombre
    libro.save(ruta)
    return ruta


FILAS = [
    _fila(1, "A", "Transferencias E1", 1000.10, 9001),
    _fila(2, "P", "Transferencias E1", 250.25, 9001, "2"),
    _fila(3, "M", "Transferencias E1", 777.00, 9002),                 # anulado: no se suma
    _fila(4, "A", "Cheque Diferido E-Check", 300.00, 9003),
    _fila(4, "A", "Cheque Diferido E-Check", 300.00, 9003),           # un E-Cheq partido en varios renglones
    _fila(5, "A", "Transferencias E1", 0, 9004),
    _fila(6, "H", "Cheque Diferido E-Check", 50.00, 9005),            # pendiente: no se suma
    _fila(7, "A", "Transferencias E1", 99.65, 9006),
]


def test_tipo_de_pago():
    assert tipo_de_pago("Transferencias E1") == TRANSFERENCIA
    assert tipo_de_pago("Cheque Diferido E-Check") == ECHEQ
    assert tipo_de_pago("E-Cheq") == ECHEQ
    assert tipo_de_pago("Efectivo") == "Otro"


def test_totales_y_estados(tmp_path):
    totales = cargar_067_final(_libro(tmp_path, FILAS))
    assert len(totales.pagos) == 8                                    # el pie «Data Refresh Date» no cuenta
    assert totales.total(TRANSFERENCIA) == pytest.approx(1350.00)     # 1000,10 + 250,25 + 0 + 99,65
    assert totales.total(ECHEQ) == pytest.approx(600.00)
    assert sorted((p.n_x1, p.estado) for p in totales.estado_distinto) == [(3, "M"), (6, "H")]
    assert not totales.solo_transferencias


def test_solo_transferencias(tmp_path):
    totales = cargar_067_final(_libro(tmp_path, [f for f in FILAS if "Check" not in f[7]]))
    assert totales.solo_transferencias
    texto, html = cuerpo_mail(totales, datetime(2026, 11, 18, 16, 30))
    assert "Total a pagar por transferencia $1.350,00" in texto
    assert "E-Cheq" not in texto and "E-Cheq" not in html


def test_excel_con_totales(tmp_path):
    totales = cargar_067_final(_libro(tmp_path, FILAS))
    salida = generar_excel(totales, tmp_path / "salida" / nombre_archivo_salida(date(2026, 11, 19)))
    assert salida.name == "Pagos Glucovil 19-11-2026 (067 final).xlsx"
    hoja = load_workbook(salida).active
    # pagos en los renglones 2 a 9; totales dos renglones debajo del último pago
    assert hoja["H11"].value == "Total Transferencias"
    assert hoja["J11"].value == "=SUM(J2:J3,J7,J9)"
    assert hoja["H12"].value == "Total E-Cheq"
    assert hoja["J12"].value == "=SUM(J5:J6)"
    assert hoja["H11"].font.bold
    # el resultado queda guardado junto a la fórmula: se ve aunque el adjunto se abra en Vista protegida
    calculado = load_workbook(salida, data_only=True).active
    assert calculado["J11"].value == pytest.approx(1350.00)
    assert calculado["J12"].value == pytest.approx(600.00)
    # si se vuelve a cargar el Excel generado, los totales viejos se reemplazan (no se duplican)
    otra = generar_excel(cargar_067_final(salida), tmp_path / "otra.xlsx")
    hoja = load_workbook(otra).active
    etiquetas = [c.value for c in hoja["H"] if isinstance(c.value, str) and c.value.startswith("Total")]
    assert etiquetas == ["Total Transferencias", "Total E-Cheq"]


def test_formula_suma():
    assert formula_suma("Y", [2, 3, 4, 7, 9, 10]) == "=SUM(Y2:Y4,Y7,Y9:Y10)"
    assert formula_suma("Y", []) == 0


def test_mail(tmp_path):
    totales = cargar_067_final(_libro(tmp_path, FILAS))
    texto, html = cuerpo_mail(totales, datetime(2026, 11, 18, 16, 30))
    assert texto.startswith("Buenas tardes,\nTotal a pagar por transferencia $1.350,00\n"
                            "Total a pagar por E-Cheq $600,00\n")
    assert "Cualquier consulta a disposición." in texto and texto.rstrip().endswith("Saludos!!")
    assert "<b>$600,00</b>" in html
    assert cuerpo_mail(totales, datetime(2026, 11, 18, 9, 0))[0].startswith("Buenos días,")
    assert asunto_mail("Pagos Glucovil {fecha}", date(2026, 11, 19)) == "Pagos Glucovil 19/11/2026"


def test_borrador_eml(tmp_path):
    adjunto = tmp_path / "Pagos.xlsx"
    adjunto.write_bytes(b"PK demo")
    para = correo.separar_direcciones("a@demo.com; b@demo.com, a@demo.com")
    assert para == ["a@demo.com", "b@demo.com"]
    assert correo.direccion_valida("tesoreria@demo.com") and not correo.direccion_valida("tesoreria demo")
    ruta = correo.armar_eml(para, ["c@demo.com"], "Pagos Glucovil 19/11/2026", "hola", "<p>hola</p>", adjunto, tmp_path)
    mensaje = BytesParser(policy=policy.default).parse(ruta.open("rb"))
    assert mensaje["X-Unsent"] == "1"
    assert mensaje["To"] == "a@demo.com, b@demo.com" and mensaje["Cc"] == "c@demo.com"
    assert [p.get_filename() for p in mensaje.iter_attachments()] == ["Pagos.xlsx"]


def test_buscar_067_final_no_se_confunde_con_el_067(tmp_path):
    carpeta = tmp_path / "liberación"
    carpeta.mkdir()
    (carpeta / "067_vouchers.xlsx").write_bytes(b"x")
    (carpeta / "067_FINAL.xlsx").write_bytes(b"x")
    assert buscar_reporte(tmp_path, "067").name == "067_vouchers.xlsx"
    assert buscar_reporte(tmp_path, "067", final=True).name == "067_FINAL.xlsx"


def test_proximo_dia_habil():
    assert proximo_dia_habil(date(2026, 11, 18)) == date(2026, 11, 19)     # miércoles → jueves
    assert proximo_dia_habil(date(2026, 11, 20)) == date(2026, 11, 23)     # viernes → lunes
