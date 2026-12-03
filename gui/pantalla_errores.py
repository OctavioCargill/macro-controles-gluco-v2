"""Errores e inconsistencias: lo que la app detectó en Controlar, Netting, Liberación y en los reportes."""

import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from gui import tema as T
from gui.pantalla_liberacion import _combo, _entrada
from gui.pantalla_netting import _boton, _panel, _tabla
from services import errores as E

logger = logging.getLogger(__name__)

ESTADOS_FILTRO = ("Pendientes", "Resueltos", "Todos los estados")
TODOS_PROCESOS = "Todos los procesos"
TODOS_TIPOS = "Todos los tipos"


def _fecha(valor):
    return valor.strftime("%d/%m/%Y %H:%M") if isinstance(valor, datetime) else ""


class PantallaErrores(ctk.CTkFrame):

    def __init__(self, master):
        super().__init__(master)
        self.master = master
        self.configure(fg_color=T.FONDO)
        self.lista = []
        self.por_clave = {}
        self._crear()

    # ------------------------------------------------------------ armado
    def _crear(self):
        cabecera = ctk.CTkFrame(self, fg_color="transparent")
        cabecera.pack(fill="x", padx=20, pady=(8, 6))
        textos = ctk.CTkFrame(cabecera, fg_color="transparent")
        textos.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(textos, text="SEGUIMIENTO · GLUCOVIL", font=T.ETIQUETA_CHICA, text_color=T.MARCA).pack(anchor="w")
        ctk.CTkLabel(textos, text="Errores e inconsistencias", font=T.TITULO_PANTALLA, text_color=T.TEXTO).pack(anchor="w")
        ctk.CTkLabel(
            textos, font=T.CUERPO, text_color=T.TEXTO_SECUNDARIO, anchor="w", justify="left", wraplength=820,
            text="Todo lo que la app detectó al controlar liquidaciones, armar el netting, liberar y leer los reportes. "
                 "Se comparte entre las PC que usan la misma carpeta de datos. Revisá cada uno y marcalo como resuelto.",
        ).pack(anchor="w")
        botones = ctk.CTkFrame(cabecera, fg_color="transparent")
        botones.pack(side="right", anchor="n", pady=(14, 0))
        _boton(botones, "Exportar a Excel", self.exportar, tipo="secundario", ancho=150, alto=34).pack(side="left")
        _boton(botones, "↻ Actualizar", self.actualizar, tipo="secundario", ancho=120, alto=34).pack(
            side="left", padx=(8, 0))

        # --- Resumen por proceso
        resumen = ctk.CTkFrame(self, fg_color="transparent")
        resumen.pack(fill="x", padx=20, pady=(4, 8))
        self.tiles = {}
        claves = ("total", E.CONTROL, E.NETTING, E.LIBERACION)
        titulos = {"total": "Pendientes", E.CONTROL: "Controlar", E.NETTING: "Netting", E.LIBERACION: "Liberación"}
        for columna, clave in enumerate(claves):
            resumen.grid_columnconfigure(columna, weight=1, uniform="tiles")
            marco = _panel(resumen)
            marco.grid(row=0, column=columna, sticky="ew", padx=(0 if columna == 0 else 6, 0 if columna == 3 else 6))
            marco.configure(cursor="hand2")
            titulo = ctk.CTkLabel(marco, text=titulos[clave], font=T.ETIQUETA_CHICA, text_color=T.TEXTO_SECUNDARIO)
            titulo.pack(anchor="w", padx=16, pady=(10, 0))
            valor = ctk.CTkLabel(marco, text="0", font=T.VALOR_DESTACADO, text_color=T.TEXTO)
            valor.pack(anchor="w", padx=16)
            detalle = ctk.CTkLabel(marco, text="", font=T.NOTA, text_color=T.TEXTO_TENUE)
            detalle.pack(anchor="w", padx=16, pady=(0, 10))
            for widget in (marco, titulo, valor, detalle):
                widget.bind("<Button-1>", lambda _e, c=clave: self._filtrar_proceso(c))
            self.tiles[clave] = (marco, valor, detalle)

        # --- Detalle y acciones (abajo)
        self.panel_detalle = _panel(self)
        self.panel_detalle.pack(side="bottom", fill="x", padx=20, pady=(0, 12))
        self.panel_detalle.grid_columnconfigure(0, weight=1)
        self.lbl_detalle_titulo = ctk.CTkLabel(self.panel_detalle, text="Elegí un renglón para ver el detalle.",
                                               font=T.ETIQUETA, text_color=T.TEXTO, anchor="w", justify="left",
                                               wraplength=1000)
        self.lbl_detalle_titulo.grid(row=0, column=0, columnspan=2, sticky="w", padx=16, pady=(10, 0))
        self.lbl_detalle = ctk.CTkLabel(self.panel_detalle, text="", font=T.CUERPO_CHICO,
                                        text_color=T.TEXTO_SECUNDARIO, anchor="w", justify="left", wraplength=1000)
        self.lbl_detalle.grid(row=1, column=0, columnspan=2, sticky="w", padx=16, pady=(2, 6))
        acciones = ctk.CTkFrame(self.panel_detalle, fg_color="transparent")
        acciones.grid(row=2, column=0, columnspan=2, sticky="ew", padx=16, pady=(0, 12))
        ctk.CTkLabel(acciones, text="Comentario", font=T.ETIQUETA_CHICA, text_color=T.TEXTO_SECUNDARIO).pack(side="left")
        self.ent_comentario = _entrada(acciones, ancho=460)
        self.ent_comentario.pack(side="left", padx=(8, 12))
        self.btn_resolver = _boton(acciones, "✓  Marcar resuelto", self.resolver, ancho=170, alto=34)
        self.btn_resolver.pack(side="left")
        self.btn_reabrir = _boton(acciones, "Reabrir", self.reabrir, tipo="secundario", ancho=110, alto=34)
        self.btn_reabrir.pack(side="left", padx=(8, 0))
        self.btn_comentar = _boton(acciones, "Solo comentar", self.comentar, tipo="secundario", ancho=130, alto=34)
        self.btn_comentar.pack(side="left", padx=(8, 0))
        self.lbl_seleccion = ctk.CTkLabel(acciones, text="", font=T.NOTA, text_color=T.TEXTO_TENUE)
        self.lbl_seleccion.pack(side="left", padx=12)

        # --- Lista con filtros
        lista = _panel(self)
        lista.pack(fill="both", expand=True, padx=20, pady=(0, 10))
        filtros = ctk.CTkFrame(lista, fg_color="transparent")
        filtros.pack(fill="x", padx=16, pady=(10, 6))
        self.combo_estado = _combo(filtros, list(ESTADOS_FILTRO), comando=lambda _v: self._llenar(), ancho=130)
        self.combo_estado.pack(side="left")
        self.combo_proceso = _combo(filtros, [TODOS_PROCESOS, *E.PROCESOS], comando=lambda _v: self._llenar(),
                                    ancho=160)
        self.combo_proceso.pack(side="left", padx=(8, 0))
        self.combo_tipo = _combo(filtros, [TODOS_TIPOS, *E.TIPOS], comando=lambda _v: self._llenar(), ancho=160)
        self.combo_tipo.pack(side="left", padx=(8, 0))
        self.ent_buscar = _entrada(filtros, ancho=260)
        self.ent_buscar.configure(placeholder_text="Buscar documento, ID, beneficiario, texto…")
        self.ent_buscar.pack(side="left", padx=(8, 0))
        self.ent_buscar.bind("<KeyRelease>", lambda _e: self._llenar())
        self.lbl_cantidad = ctk.CTkLabel(filtros, text="", font=T.ETIQUETA_CHICA, text_color=T.TEXTO_SECUNDARIO)
        self.lbl_cantidad.pack(side="right")

        columnas = ("Estado", "Proceso", "Etapa", "Tipo", "Referencia", "Detalle", "Última vez", "Días")
        marco, self.tabla = _tabla(lista, columnas, {
            "Estado": 80, "Proceso": 85, "Etapa": 165, "Tipo": 125, "Referencia": 185, "Detalle": 340,
            "Última vez": 125, "Días": 45}, alto=10, derecha=("Días",), estirar=("Detalle",))
        self.tabla.configure(selectmode="extended")
        self.tabla.tag_configure("pendiente_app", foreground=T.ERROR)
        self.tabla.tag_configure("pendiente", foreground=T.TEXTO)
        self.tabla.tag_configure("resuelto", foreground=T.TEXTO_TENUE)
        self.tabla.bind("<<TreeviewSelect>>", lambda _e: self._mostrar_detalle())
        marco.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        self._mostrar_detalle()

    # ------------------------------------------------------------ datos
    def al_mostrar(self):
        self.actualizar()

    def actualizar(self):
        E.esperar_anotaciones(timeout=3)
        try:
            self.lista = E.problemas()
        except Exception as exc:
            logger.exception("No se pudo leer el registro de errores")
            messagebox.showerror("Errores e inconsistencias", f"No se pudo leer el registro de errores:\n{exc}")
            self.lista = []
        self.por_clave = {p.clave: p for p in self.lista}
        self._pintar_resumen()
        self._llenar()

    def _pintar_resumen(self):
        pendientes = [p for p in self.lista if p.estado == E.PENDIENTE]
        for clave, (marco, valor, detalle) in self.tiles.items():
            del_proceso = pendientes if clave == "total" else [p for p in pendientes if p.proceso == clave]
            cantidad = len(del_proceso)
            valor.configure(text=str(cantidad), text_color=T.AVISO if cantidad else T.OK)
            if clave == "total":
                resueltos = sum(1 for p in self.lista if p.estado == E.RESUELTO)
                detalle.configure(text=f"Resueltos: {resueltos}")
            else:
                por_tipo = {}
                for p in del_proceso:
                    por_tipo[p.tipo] = por_tipo.get(p.tipo, 0) + 1
                detalle.configure(text=" · ".join(f"{t}: {n}" for t, n in por_tipo.items()) or "Sin pendientes")
            marco.configure(border_color=T.AVISO if cantidad else T.BORDE, border_width=2 if cantidad else 1)

    def _filtrar_proceso(self, clave):
        self.combo_proceso.set(TODOS_PROCESOS if clave == "total" else clave)
        self.combo_estado.set("Pendientes")
        self._llenar()

    def _filtrados(self):
        estado = self.combo_estado.get()
        proceso = self.combo_proceso.get()
        tipo = self.combo_tipo.get()
        texto = E._normalizar(self.ent_buscar.get())
        for problema in self.lista:
            if estado == "Pendientes" and problema.estado != E.PENDIENTE:
                continue
            if estado == "Resueltos" and problema.estado != E.RESUELTO:
                continue
            if proceso != TODOS_PROCESOS and problema.proceso != proceso:
                continue
            if tipo != TODOS_TIPOS and problema.tipo != tipo:
                continue
            if texto and texto not in E._normalizar(" ".join((
                    problema.referencia, problema.detalle, problema.etapa, problema.archivo, problema.comentario,
                    problema.clave))):
                continue
            yield problema

    def _llenar(self):
        seleccion = set(self.tabla.selection())
        self.tabla.delete(*self.tabla.get_children())
        cantidad = 0
        for problema in self._filtrados():
            cantidad += 1
            if problema.estado == E.RESUELTO:
                tag = "resuelto"
            elif problema.tipo == E.ERROR_APP:
                tag = "pendiente_app"
            else:
                tag = "pendiente"
            self.tabla.insert("", "end", iid=problema.clave, tags=(tag,), values=(
                problema.estado, problema.proceso, problema.etapa, problema.tipo, problema.referencia,
                problema.detalle, _fecha(problema.ultima_vez), problema.dias))
        total = len(self.lista)
        self.lbl_cantidad.configure(text=f"{cantidad} de {total}")
        visibles = [c for c in seleccion if self.tabla.exists(c)]
        if visibles:
            self.tabla.selection_set(visibles)
        self._mostrar_detalle()

    def _seleccionados(self):
        return [self.por_clave[c] for c in self.tabla.selection() if c in self.por_clave]

    def _mostrar_detalle(self):
        elegidos = self._seleccionados()
        hay = bool(elegidos)
        for boton in (self.btn_resolver, self.btn_reabrir):
            boton.configure(state="normal" if hay else "disabled")
        self.btn_comentar.configure(state="normal" if len(elegidos) == 1 else "disabled")
        if not hay:
            self.lbl_detalle_titulo.configure(text="Elegí uno o varios renglones (Ctrl o Shift) para ver el detalle "
                                                   "y marcarlos como resueltos.")
            self.lbl_detalle.configure(text="")
            self.lbl_seleccion.configure(text="")
            return
        if len(elegidos) > 1:
            pendientes = sum(1 for p in elegidos if p.estado == E.PENDIENTE)
            self.lbl_detalle_titulo.configure(text=f"{len(elegidos)} renglones elegidos ({pendientes} pendientes).")
            self.lbl_detalle.configure(text="El comentario se guarda en todos al marcarlos resueltos o reabrirlos.")
            self.lbl_seleccion.configure(text="")
            return
        p = elegidos[0]
        self.lbl_detalle_titulo.configure(text=f"{p.referencia + ' · ' if p.referencia else ''}{p.detalle}")
        lineas = [f"{p.proceso} · {p.etapa} · {p.tipo} · ID {p.clave}" + (f" · archivo {p.archivo}" if p.archivo else ""),
                  f"Detectado el {_fecha(p.detectado)} por {p.detectado_por}  ·  última vez {_fecha(p.ultima_vez)}"
                  f"  ·  apareció {p.dias} día(s)"]
        if p.estado == E.RESUELTO:
            lineas.append(f"Resuelto el {_fecha(p.resuelto_el)} por {p.resuelto_por}")
        if p.comentario:
            lineas.append(f"Comentario: {p.comentario}")
        self.lbl_detalle.configure(text="\n".join(lineas))
        self.lbl_seleccion.configure(text=p.estado)

    # ------------------------------------------------------------ acciones
    def _cambiar(self, funcion, verbo, filtro):
        elegidos = [p for p in self._seleccionados() if filtro(p)]
        if not elegidos:
            messagebox.showinfo("Errores e inconsistencias", f"Los renglones elegidos ya están {verbo}s.")
            return
        comentario = self.ent_comentario.get().strip()
        if funcion is E.resolver and not comentario and not messagebox.askyesno(
                "Marcar resuelto", "¿Marcar como resuelto sin comentario?\n\nConviene anotar qué se hizo "
                                   "(por ejemplo «Se corrigió en E1» o «Se avisó al comercial»)."):
            return
        if not funcion([p.clave for p in elegidos], comentario):
            messagebox.showwarning("Errores e inconsistencias", "No se pudo guardar en la carpeta de datos; quedó "
                                                                "guardado en esta PC y se va a subir la próxima vez.")
        self.ent_comentario.delete(0, "end")
        self.actualizar()
        self._avisar_menu()

    def resolver(self):
        self._cambiar(E.resolver, "resuelto", lambda p: p.estado == E.PENDIENTE)

    def reabrir(self):
        self._cambiar(E.reabrir, "pendiente", lambda p: p.estado == E.RESUELTO)

    def comentar(self):
        elegidos = self._seleccionados()
        comentario = self.ent_comentario.get().strip()
        if len(elegidos) != 1 or not comentario:
            messagebox.showinfo("Comentar", "Elegí un renglón y escribí el comentario.")
            return
        E.comentar(elegidos[0].clave, comentario)
        self.ent_comentario.delete(0, "end")
        self.actualizar()

    def _avisar_menu(self):
        menu = self.master.frames.get("inicio")
        if hasattr(menu, "actualizar_errores"):
            menu.actualizar_errores()

    def exportar(self):
        filas = list(self._filtrados())
        if not filas:
            messagebox.showinfo("Exportar", "No hay renglones con los filtros elegidos.")
            return
        ruta = filedialog.asksaveasfilename(
            title="Exportar errores e inconsistencias", defaultextension=".xlsx",
            initialfile=f"Errores_Glucovil_{datetime.now():%d-%m-%Y}.xlsx", filetypes=[("Excel", "*.xlsx")])
        if not ruta:
            return
        try:
            E.exportar_excel(filas, ruta)
        except PermissionError:
            messagebox.showerror("Exportar", "No se pudo guardar: el archivo está abierto en Excel.")
            return
        except Exception as exc:
            logger.exception("No se pudo exportar el registro de errores")
            messagebox.showerror("Exportar", f"No se pudo exportar:\n{exc}")
            return
        if messagebox.askyesno("Exportar", f"Se exportaron {len(filas)} renglones.\n\n¿Abrir el archivo?"):
            try:
                if sys.platform == "win32":
                    os.startfile(ruta)  # noqa: S606
            except OSError:
                logger.exception("No se pudo abrir %s", Path(ruta).name)
