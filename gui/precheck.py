"""Ventana de confirmación del precheck previo a los procesos."""

from tkinter import ttk

import customtkinter as ctk

from gui import tema as T
from precheck import hay_errores_criticos, validar_precheck
from services import errores
from services.auditoria_ejecuciones import registrar_error_log

def mostrar_precheck(parent, modulo, rutas):
    filas = validar_precheck(modulo, rutas)
    errores = hay_errores_criticos(filas)
    if errores:
        detalle_log = "; ".join(
            f'{fila["archivo"]}: {fila["observacion"]} ({fila["ruta"] or "sin ruta"})'
            for fila in filas if fila["estado"] == "ERROR"
        )
        registrar_error_log(f"Precheck bloqueó {str(modulo).upper()}: {detalle_log}")
        errores.anotar_en_segundo_plano(errores.de_precheck(modulo, filas))
    ventana = ctk.CTkToplevel(parent)
    ventana.title("Precheck de ejecución")
    ventana.configure(fg_color=T.FONDO)
    ventana.geometry("1100x500")
    ventana.minsize(900, 420)
    ventana.transient(parent.winfo_toplevel())
    ventana.grab_set()
    ventana.protocol("WM_DELETE_WINDOW", ventana.destroy)

    cuerpo = ctk.CTkFrame(ventana, fg_color="transparent")
    cuerpo.pack(fill="both", expand=True, padx=20, pady=18)
    ctk.CTkLabel(
        cuerpo, text=f"PRECHECK DE EJECUCIÓN · {str(modulo).upper()}",
        font=T.TITULO_PANTALLA, text_color=T.TEXTO,
    ).pack(anchor="w")
    ctk.CTkLabel(
        cuerpo, text="Se verificaron existencia, tamaño, fechas y estructura de los archivos requeridos.",
        font=T.CUERPO, text_color=T.TEXTO_SECUNDARIO,
    ).pack(anchor="w", pady=(2, 12))

    marco = ctk.CTkFrame(cuerpo, fg_color=T.SUPERFICIE, border_width=1, border_color=T.BORDE)
    marco.pack(fill="both", expand=True)
    columnas = ("archivo", "estado", "tamano", "creacion", "modificacion", "observacion")
    tabla = ttk.Treeview(marco, columns=columnas, show="headings", height=11)
    encabezados = {
        "archivo": ("Archivo", 150), "estado": ("Estado", 110), "tamano": ("Tamaño", 100),
        "creacion": ("Fecha creación", 145), "modificacion": ("Última modificación", 160),
        "observacion": ("Observación", 420),
    }
    for columna, (titulo, ancho) in encabezados.items():
        tabla.heading(columna, text=titulo)
        tabla.column(columna, width=ancho, stretch=columna in ("archivo", "observacion"))
    tabla.tag_configure("OK", foreground=T.OK)
    tabla.tag_configure("ADVERTENCIA", foreground=T.AVISO)
    tabla.tag_configure("ERROR", foreground=T.ERROR)
    for fila in filas:
        tabla.insert(
            "", "end", tags=(fila["estado"],),
            values=(
                fila["archivo"],
                {"OK": "🟢 Correcto", "ADVERTENCIA": "🟡 Advertencia", "ERROR": "🔴 Error"}[fila["estado"]],
                f'{fila["tamano"]:,} bytes',
                fila["creacion"],
                fila["modificacion"],
                fila["observacion"] if fila["estado"] != "ERROR" else
                f'{fila["observacion"]} ({fila["ruta"]})',
            ),
        )
    tabla.pack(fill="both", expand=True, padx=8, pady=8)

    acciones = ctk.CTkFrame(cuerpo, fg_color="transparent")
    acciones.pack(fill="x", pady=(12, 0))
    if errores:
        fallas = [
            f'{fila["archivo"]}: {fila["observacion"]} Ruta: {fila["ruta"] or "(sin ruta)"}'
            for fila in filas if fila["estado"] == "ERROR"
        ]
        ctk.CTkLabel(
            acciones, text="Proceso bloqueado. Corrija los errores críticos indicados.",
            font=T.ETIQUETA, text_color=T.ERROR,
        ).pack(side="left")
        detalle = "\n".join(fallas)
        ctk.CTkButton(
            acciones, text="Ver motivo", width=120, command=lambda: _mostrar_detalle(ventana, detalle),
            fg_color=T.SECUNDARIO, hover_color=T.SECUNDARIO_HOVER, text_color=T.TEXTO_SOBRE_SECUNDARIO,
        ).pack(side="left", padx=(8, 0))
    else:
        ctk.CTkLabel(
            acciones, text="Sin errores críticos. Las advertencias no impiden continuar.",
            font=T.CUERPO_CHICO, text_color=T.AVISO if any(f["estado"] == "ADVERTENCIA" for f in filas) else T.OK,
        ).pack(side="left")

    aceptado = {"valor": False}

    def continuar():
        aceptado["valor"] = True
        ventana.destroy()

    ctk.CTkButton(
        acciones, text="Continuar", command=continuar, state="disabled" if errores else "normal",
        width=140, fg_color=T.PRIMARIO, hover_color=T.PRIMARIO_HOVER, font=T.BOTON,
    ).pack(side="right", padx=(8, 0))
    ctk.CTkButton(
        acciones, text="Cancelar", command=ventana.destroy, width=120,
        fg_color=T.SECUNDARIO, hover_color=T.SECUNDARIO_HOVER, text_color=T.TEXTO_SOBRE_SECUNDARIO,
    ).pack(side="right")
    ventana.wait_window()
    return aceptado["valor"]


def _mostrar_detalle(parent, detalle):
    mensaje = ctk.CTkToplevel(parent)
    mensaje.title("Errores críticos del precheck")
    mensaje.configure(fg_color=T.FONDO)
    mensaje.geometry("700x300")
    mensaje.transient(parent)
    ctk.CTkTextbox(mensaje, wrap="word").pack(fill="both", expand=True, padx=14, pady=14)
    texto = next(widget for widget in mensaje.winfo_children() if isinstance(widget, ctk.CTkTextbox))
    texto.insert("1.0", detalle)
    texto.configure(state="disabled")
    ctk.CTkButton(mensaje, text="Cerrar", command=mensaje.destroy, width=110).pack(pady=(0, 14))
