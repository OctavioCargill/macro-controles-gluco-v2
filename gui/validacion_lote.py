"""Ventana de validación de capturas y facturas para varias liquidaciones."""

import logging
import shutil
import threading
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import customtkinter as ctk
import pandas as pd

from gui import tema as T
from gui.validacion_detalle import leer_tolerancia
from services import errores
from services.auditoria import APP_DATA_PATH
from validacion import lote
from validacion.comparador import comparar_captura, comparar_factura

logger = logging.getLogger(__name__)


def _valor_fila(fila, columnas):
    for columna in columnas:
        if columna not in fila.index:
            continue
        valor = fila.get(columna)
        if pd.isna(valor):
            continue
        if isinstance(valor, float) and valor.is_integer():
            valor = int(valor)
        texto = str(valor).strip()
        if texto and texto.lower() not in ("nan", "none"):
            return texto
    return ""


def dataframe_liquidaciones_visibles(df_original, df_visible):
    if "Numero Doc" not in df_original.columns or "Numero Doc" not in df_visible.columns:
        return df_original.iloc[0:0].copy()
    documentos = {
        str(numero_doc).strip()
        for numero_doc in df_visible["Numero Doc"]
        if pd.notna(numero_doc) and str(numero_doc).strip()
    }
    mascara = df_original["Numero Doc"].astype(str).str.strip().isin(documentos)
    return df_original.loc[mascara].copy()


def _copiar_archivos(rutas, carpeta):
    rutas = list(rutas)
    carpeta = Path(carpeta)
    carpeta.mkdir(parents=True, exist_ok=True)
    no_admitidos = [Path(ruta).name for ruta in rutas
                    if Path(ruta).suffix.lower() != ".pdf"
                    and Path(ruta).suffix.lower() not in lote.EXTENSIONES_IMAGEN]
    if no_admitidos:
        raise ValueError("Tipo de archivo no admitido: " + ", ".join(no_admitidos))
    copiados = []
    for ruta in rutas:
        origen = Path(ruta)
        extension = origen.suffix.lower()
        if extension != ".pdf" and extension not in lote.EXTENSIONES_IMAGEN:
            continue
        destino = carpeta / origen.name
        if origen.resolve() == destino.resolve():
            copiados.append(destino)
            continue
        if destino.exists():
            base, sufijo = origen.stem, 2
            while destino.exists():
                destino = carpeta / f"{base} ({sufijo}){extension}"
                sufijo += 1
        shutil.copy2(origen, destino)
        copiados.append(destino)
    return copiados


class SelectorLiquidaciones(ctk.CTkToplevel):
    def __init__(self, owner, df_visible, on_select):
        super().__init__(owner.winfo_toplevel())
        self.owner = owner
        self.df_visible = df_visible.copy()
        self.on_select = on_select
        self._documentos = {}

        self.title("Elegir liquidaciones")
        self.geometry("850x600")
        self.minsize(700, 450)
        self.transient(owner.winfo_toplevel())
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        marco = ctk.CTkFrame(self, fg_color=T.FONDO)
        marco.pack(fill="both", expand=True, padx=18, pady=14)
        ctk.CTkLabel(
            marco, text="Elegí las liquidaciones para validar", font=T.TITULO_PANTALLA, text_color=T.TEXTO
        ).pack(anchor="w", pady=(0, 4))
        fecha = owner.combo_fecha.get()
        tipo = owner.combo_tipo.get()
        ctk.CTkLabel(
            marco,
            text=f"Filtro actual — Fecha: {fecha} · Tipo: {tipo}. Usá Ctrl/Shift para elegir varias filas.",
            font=T.NOTA, text_color=T.TEXTO_TENUE,
        ).pack(anchor="w", pady=(0, 10))

        columnas = ("Doc", "COE", "Beneficiario")
        self.tabla = ttk.Treeview(marco, columns=columnas, show="headings", selectmode="extended")
        for columna, ancho in (("Doc", 130), ("COE", 220), ("Beneficiario", 420)):
            self.tabla.heading(columna, text=columna)
            self.tabla.column(columna, width=ancho, anchor="w", stretch=columna == "Beneficiario")
        self.tabla.pack(fill="both", expand=True, pady=(0, 10))

        documentos = (
            self.df_visible.dropna(subset=["Numero Doc"]).drop_duplicates(subset=["Numero Doc"])
            if "Numero Doc" in self.df_visible.columns else self.df_visible.iloc[0:0]
        )
        for indice, (_, fila) in enumerate(documentos.iterrows()):
            numero_doc = str(fila["Numero Doc"]).strip()
            beneficiario = _valor_fila(
                fila, ("Nombre Beneficiario del Pago", "Nombre Beneficiario de Cesion", "Nombre Beneficiario Contrato")
            )
            coe = _valor_fila(fila, lote.COE_COLUMNAS)
            item = str(indice)
            self._documentos[item] = numero_doc
            self.tabla.insert("", "end", iid=item, values=(numero_doc, coe, beneficiario))

        acciones = ctk.CTkFrame(marco, fg_color="transparent")
        acciones.pack(fill="x")
        estilo = dict(height=34, corner_radius=T.RADIO_BOTON, font=T.ETIQUETA_CHICA,
                      fg_color=T.SECUNDARIO, hover_color=T.SECUNDARIO_HOVER,
                      text_color=T.TEXTO_SOBRE_SECUNDARIO)
        ctk.CTkButton(acciones, text="Seleccionar todas", command=self._seleccionar_todas, **estilo).pack(
            side="left", padx=(0, 8))
        ctk.CTkButton(acciones, text="Limpiar", command=self._limpiar, **estilo).pack(side="left", padx=8)
        ctk.CTkButton(
            acciones, text="Comparar selección", command=self._continuar_seleccion, **estilo
        ).pack(side="right", padx=(8, 0))
        ctk.CTkButton(
            acciones, text="Comparar todas las visibles", command=self._continuar_todas, **estilo
        ).pack(side="right", padx=8)
        self.grab_set()

    def _seleccionar_todas(self):
        self.tabla.selection_set(*self.tabla.get_children())

    def _limpiar(self):
        self.tabla.selection_remove(*self.tabla.selection())

    def _continuar_seleccion(self):
        seleccion = self.tabla.selection()
        if not seleccion:
            messagebox.showinfo("Elegir liquidaciones", "Seleccioná una o varias filas.", parent=self)
            return
        self._continuar([self._documentos[item] for item in seleccion])

    def _continuar_todas(self):
        self._continuar(list(self._documentos.values()))

    def _continuar(self, numeros_doc):
        visibles = dataframe_liquidaciones_visibles(self.owner.df_original, self.df_visible)
        seleccionados = {
            str(numero_doc).strip() for numero_doc in numeros_doc
        }
        df_seleccionado = visibles[
            visibles["Numero Doc"].astype(str).str.strip().isin(seleccionados)
        ].copy()
        self.destroy()
        self.on_select(df_seleccionado)


class VentanaValidacionLote(ctk.CTkToplevel):
    def __init__(self, owner, dataframe, archivos_agregados=()):
        super().__init__(owner.winfo_toplevel())
        self.owner = owner
        self.carpeta = Path(APP_DATA_PATH) / "validacion"
        self.df = dataframe.copy()
        self.df_todos = owner.df_original.copy()
        self._cancelar = threading.Event()
        self._procesando = False
        self._cerrar_pendiente = False
        self._archivos_leidos = []
        self._errores_lectura = {}
        self._asignaciones_manuales = {}
        self._item_archivo = {}
        self._duplicados = []
        self._documentos = {}

        self.title("Validar en lote")
        self.geometry("1180x740")
        self.minsize(900, 600)
        self.transient(owner.winfo_toplevel())
        self.protocol("WM_DELETE_WINDOW", self._cerrar)

        self._construir_interfaz()
        try:
            agregados = _copiar_archivos(archivos_agregados, self.carpeta)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Agregar archivos", f"No se pudieron copiar los archivos:\n{exc}", parent=self)
            agregados = []
        texto = f"{len(agregados)} archivo(s) copiado(s)." if archivos_agregados else ""
        self.lbl_estado.configure(text=texto or f"Carpeta compartida: {self.carpeta}")
        self.after(100, self.procesar)

    def nuevo_lote(self, dataframe, archivos_agregados=()):
        if self._procesando:
            messagebox.showinfo("Validar en lote", "Esperá a que termine el lote actual o cancelalo.", parent=self)
            return
        if archivos_agregados:
            try:
                agregados = _copiar_archivos(archivos_agregados, self.carpeta)
            except (OSError, ValueError) as exc:
                messagebox.showerror("Agregar archivos", f"No se pudieron copiar los archivos:\n{exc}", parent=self)
                return
            self.lbl_estado.configure(text=f"{len(agregados)} archivo(s) copiado(s).")
        self.df = dataframe.copy()
        self.df_todos = self.owner.df_original.copy()
        self._documentos = {}
        self._asignaciones_manuales.clear()
        self.deiconify()
        self.lift()
        self.procesar()

    def _construir_interfaz(self):
        marco = ctk.CTkFrame(self, fg_color=T.FONDO)
        marco.pack(fill="both", expand=True, padx=18, pady=14)
        ctk.CTkLabel(marco, text="Validación en lote", font=T.TITULO_PANTALLA, text_color=T.TEXTO).pack(
            anchor="w", pady=(0, 4))
        ctk.CTkLabel(marco, text=str(self.carpeta), font=T.NOTA, text_color=T.TEXTO_TENUE).pack(anchor="w")

        acciones = ctk.CTkFrame(marco, fg_color="transparent")
        acciones.pack(fill="x", pady=(12, 4))
        estilo = dict(height=34, corner_radius=T.RADIO_BOTON, font=T.ETIQUETA_CHICA,
                      fg_color=T.SECUNDARIO, hover_color=T.SECUNDARIO_HOVER,
                      text_color=T.TEXTO_SOBRE_SECUNDARIO)
        ctk.CTkButton(acciones, text="Agregar archivos…", command=self._agregar_archivos, **estilo).pack(
            side="left", padx=(0, 8))
        ctk.CTkButton(acciones, text="Procesar carpeta", command=self.procesar, **estilo).pack(
            side="left", padx=8)
        self.btn_cancelar = ctk.CTkButton(
            acciones, text="Cancelar", command=self._cancelar_proceso, width=100, state="disabled", **estilo
        )
        self.btn_cancelar.pack(side="right")

        progreso = ctk.CTkFrame(marco, fg_color="transparent")
        progreso.pack(fill="x", pady=(2, 8))
        self.barra = ctk.CTkProgressBar(progreso, height=12)
        self.barra.pack(side="left", fill="x", expand=True, padx=(0, 12))
        self.barra.set(0)
        self.lbl_estado = ctk.CTkLabel(
            progreso, text="", font=T.NOTA, text_color=T.TEXTO_TENUE, anchor="e", width=300
        )
        self.lbl_estado.pack(side="right")

        contadores = ctk.CTkFrame(marco, fg_color=T.SUPERFICIE, corner_radius=10)
        contadores.pack(fill="x", pady=(0, 10))
        self._contadores = {}
        for clave, etiqueta in (
            ("ok", "Todo OK"), ("diferencias", "Con diferencias"), ("incompletas", "Incompletas o a revisar"),
            ("sin_captura", "Sin captura"),
            ("sin_factura", "Sin factura"), ("sin_asignar", "Archivos sin asignar"),
        ):
            panel = ctk.CTkFrame(contadores, fg_color="transparent")
            panel.pack(side="left", expand=True, fill="x", padx=10, pady=8)
            ctk.CTkLabel(panel, text=etiqueta, font=T.NOTA, text_color=T.TEXTO_TENUE).pack()
            contador = ctk.CTkLabel(panel, text="0", font=T.SUBTITULO, text_color=T.TEXTO)
            contador.pack()
            self._contadores[clave] = contador

        lbl_liquidaciones = ctk.CTkLabel(marco, text="Liquidaciones", font=T.SUBTITULO, text_color=T.TEXTO)
        lbl_liquidaciones.pack(anchor="w")
        columnas = ("Doc", "COE", "Beneficiario", "Captura", "Factura")
        self.tabla = ttk.Treeview(marco, columns=columnas, show="headings", height=8)   # deja ver «Sin asignar»
        anchos = (105, 190, 350, 160, 160)
        for columna, ancho in zip(columnas, anchos):
            self.tabla.heading(columna, text=columna)
            self.tabla.column(columna, width=ancho, anchor="w", stretch=columna == "Beneficiario")
        self.tabla.pack(fill="both", expand=True, pady=(4, 10))
        self.tabla.tag_configure("ok", foreground=T.OK)
        self.tabla.tag_configure("diferencias", foreground=T.ERROR)
        self.tabla.tag_configure("incompleta", foreground=T.AVISO)
        self.tabla.bind("<Double-1>", self._abrir_detalle)

        # «Sin asignar» va abajo de todo y se ubica antes que la lista: si la ventana es chica, se achica la
        # lista de liquidaciones y no se pierden de vista los archivos sin asignar ni el botón para asignarlos.
        lbl_sin_asignar = ctk.CTkLabel(marco, text="Sin asignar", font=T.SUBTITULO, text_color=T.TEXTO)
        self.tabla_sin_asignar = ttk.Treeview(
            marco, columns=("Archivo", "Tipo", "Motivo"), show="headings", height=4, selectmode="browse"
        )
        for columna, ancho in (("Archivo", 300), ("Tipo", 90), ("Motivo", 500)):
            self.tabla_sin_asignar.heading(columna, text=columna)
            self.tabla_sin_asignar.column(columna, width=ancho, anchor="w", stretch=columna == "Motivo")
        asignar = ctk.CTkFrame(marco, fg_color="transparent")
        asignar.pack(side="bottom", fill="x", before=lbl_liquidaciones)
        self.tabla_sin_asignar.pack(side="bottom", fill="x", pady=(4, 6), before=lbl_liquidaciones)
        lbl_sin_asignar.pack(side="bottom", anchor="w", before=lbl_liquidaciones)
        self.combo_doc = ctk.CTkComboBox(asignar, values=[], width=260, state="readonly")
        self.combo_doc.pack(side="left")
        ctk.CTkButton(
            asignar, text="Asignar y validar", command=self._asignar_manual, width=160, height=32,
            corner_radius=T.RADIO_BOTON, fg_color=T.PRIMARIO, hover_color=T.PRIMARIO_HOVER,
            text_color=T.TEXTO_SOBRE_COLOR, font=T.ETIQUETA_CHICA,
        ).pack(side="left", padx=10)

    def _agregar_archivos(self):
        rutas = filedialog.askopenfilenames(
            parent=self, title="Agregar capturas y facturas",
            filetypes=[("Capturas y facturas", "*.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff *.pdf"),
                       ("Todos los archivos", "*.*")],
        )
        if not rutas:
            return
        try:
            copiados = _copiar_archivos(rutas, self.carpeta)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Agregar archivos", f"No se pudieron copiar los archivos:\n{exc}", parent=self)
            return
        self.lbl_estado.configure(text=f"{len(copiados)} archivo(s) copiado(s).")
        self.procesar()

    def procesar(self):
        if self._procesando:
            return
        if not self.carpeta.exists():
            self.carpeta.mkdir(parents=True, exist_ok=True)
        archivos = sorted(
            (ruta for ruta in self.carpeta.iterdir()
             if ruta.is_file() and (ruta.suffix.lower() == ".pdf" or ruta.suffix.lower() in lote.EXTENSIONES_IMAGEN)),
            key=lambda ruta: ruta.name.lower(),
        )
        if not archivos:
            self._archivos_leidos = []
            self._renderizar_resumen({}, [], [], {})
            self.lbl_estado.configure(text="No hay capturas ni facturas en la carpeta.")
            return

        self._cancelar.clear()
        self._procesando = True
        self.btn_cancelar.configure(state="normal")
        self.barra.set(0)
        self.lbl_estado.configure(text="Preparando campos de las liquidaciones…")
        threading.Thread(target=self._trabajar, args=(archivos,), daemon=True).start()

    def _trabajar(self, rutas):
        indice = lote.IndiceLecturas(self.carpeta)
        leidos = []
        errores_lectura = {}
        total = len(rutas)
        self.after(0, self._progreso, 0, total * 2, "Preparando campos de las liquidaciones…")
        documentos = lote._indice_documentos(self.df)[0]
        for numero_doc in documentos:
            if self._cancelar.is_set():
                break
            self.owner._preparar_campos_lote(numero_doc, self.df)
        for posicion, ruta in enumerate(rutas, start=1):
            if self._cancelar.is_set():
                break
            tipo = "factura" if ruta.suffix.lower() == ".pdf" else "captura"
            try:
                renglones = indice.leer(ruta)
            except Exception as exc:
                logger.exception("No se pudo leer %s para validar en lote", ruta)
                renglones = []
                errores_lectura[str(ruta)] = str(exc)
            leidos.append(lote.ArchivoLote(ruta, tipo, renglones))
            self.after(0, self._progreso, posicion, total * 2, f"Leyendo {posicion} de {total} archivos…")

        if self._cancelar.is_set():
            self.after(0, self._terminar, leidos, errores_lectura, {}, {}, (), True)
            return

        # Las asignaciones manuales de antes se recuerdan (las de esta ventana mandan sobre las guardadas).
        registro = lote.RegistroAsignaciones(self.carpeta)
        manuales = {**registro.manuales([archivo.ruta for archivo in leidos]), **self._asignaciones_manuales}
        documentos_todos, asignados_todos, sin_asignar, duplicados_todos = lote.asignar_archivos(
            leidos, self.df_todos, manuales
        )
        for numero_doc, por_tipo in asignados_todos.items():
            for archivo in por_tipo.values():
                registro.recordar(archivo.ruta, numero_doc, manual=str(archivo.ruta) in self._asignaciones_manuales)
        for duplicado in duplicados_todos:
            registro.recordar(duplicado.reemplazado, duplicado.numero_doc)
        # Archivos que ya no hacen falta en la carpeta: usados con una liquidación que salió de los reportes,
        # o sin asignar hace más de una semana. Se mueven a procesados/AAAA-MM-DD (no se borran).
        para_archivar, sin_asignar = lote.elegir_para_archivar(sin_asignar, registro, documentos_todos)
        archivados = []
        for archivo, motivo in para_archivar:
            subcarpeta = "" if motivo.startswith("ya usado") else "sin_asignar"
            movidos = lote.archivar([archivo.ruta], self.carpeta, subcarpeta=subcarpeta)
            if movidos:
                archivados.append((archivo.ruta.name, motivo))
        registro.guardar()
        documentos = lote._indice_documentos(self.df)[0]
        seleccionados = set(documentos)
        asignados = {
            numero_doc: por_tipo for numero_doc, por_tipo in asignados_todos.items()
            if numero_doc in seleccionados
        }
        duplicados = [duplicado for duplicado in duplicados_todos if duplicado.numero_doc in seleccionados]
        tolerancia = leer_tolerancia()
        resultados = {}
        cantidad = sum(len(por_tipo) for por_tipo in asignados.values())
        completados = 0
        fallas = {}
        for numero_doc, por_tipo in asignados.items():
            if self._cancelar.is_set():
                break
            campos_por_origen = self.owner._campos_validacion.get(numero_doc, {})
            for tipo, archivo in por_tipo.items():
                if self._cancelar.is_set():
                    break
                try:
                    campos = campos_por_origen.get(tipo, [])
                    if tipo == "captura":
                        validacion = comparar_captura(campos, archivo.renglones, archivo.ruta.name)
                    else:
                        validacion = comparar_factura(
                            campos, archivo.renglones, archivo.ruta.name, tolerancia_pct=tolerancia
                        )
                    resultados[(numero_doc, tipo)] = (validacion, archivo.ruta)
                except Exception as exc:
                    logger.exception("No se pudo comparar %s para el documento %s", archivo.ruta, numero_doc)
                    fallas[str(archivo.ruta)] = str(exc)
                completados += 1
                self.after(
                    0, self._progreso, total + completados, total + max(cantidad, 1),
                    f"Comparando {completados} de {cantidad} archivos…",
                )
        if not self._cancelar.is_set():
            self.after(0, self._progreso, total + max(cantidad, 1), total + max(cantidad, 1),
                       "Finalizando el resumen…")
        self.after(
            0, self._terminar, leidos, errores_lectura, documentos, resultados,
            (sin_asignar, duplicados, fallas, archivados), self._cancelar.is_set(),
        )

    def _progreso(self, terminado, total, texto):
        self.barra.set(terminado / total if total else 0)
        self.lbl_estado.configure(text=texto)

    def _terminar(self, leidos, errores_lectura, documentos, resultados, detalle, cancelado):
        self._procesando = False
        self.btn_cancelar.configure(state="disabled")
        self._archivos_leidos = leidos
        self._errores_lectura = errores_lectura
        if detalle:
            sin_asignar, duplicados, fallas, archivados = detalle
        else:
            sin_asignar, duplicados, fallas, archivados = [], [], {}, []
        self._duplicados = duplicados
        self._documentos = documentos or lote._indice_documentos(self.df)[0]

        for (numero_doc, origen), (validacion, ruta) in resultados.items():
            self.owner._validaciones.setdefault(numero_doc, {})[origen] = validacion
            if origen == "factura":
                self.owner._facturas_cargadas[numero_doc] = ruta
            errores.anotar_en_segundo_plano(errores.de_validacion(numero_doc, validacion))
        if self.owner.detalle_abierto():
            self.owner._pintar_validacion(self.owner._doc_detalle)

        self._renderizar_resumen(resultados, sin_asignar, duplicados, errores_lectura, fallas)
        mensajes = []
        if archivados:
            mensajes.append(f"{len(archivados)} archivo(s) viejo(s) movido(s) a procesados.")
            logger.info("Validación en lote: archivados %s", archivados)
        if duplicados:
            mensajes.append(f"{len(duplicados)} duplicado(s): se conservó el archivo más nuevo.")
        if errores_lectura or fallas:
            mensajes.append(f"{len(errores_lectura) + len(fallas)} archivo(s) con error.")
        if cancelado:
            mensajes.append("Proceso cancelado; se conservaron los resultados terminados.")
        self.lbl_estado.configure(text="  ·  ".join(mensajes) or "Validación en lote finalizada.")
        if errores_lectura or fallas:
            detalle_errores = [
                f"{Path(ruta).name}: {motivo}" for ruta, motivo in list(errores_lectura.items()) + list(fallas.items())
            ]
            messagebox.showwarning(
                "Errores en validación en lote", "\n".join(detalle_errores[:12]), parent=self
            )
        if duplicados:
            detalle_duplicados = [
                f"Doc {duplicado.numero_doc} ({duplicado.tipo}): se conserva {duplicado.conservado.name}; "
                f"se omite {duplicado.reemplazado.name}."
                for duplicado in duplicados[:12]
            ]
            messagebox.showwarning("Archivos duplicados", "\n".join(detalle_duplicados), parent=self)
        if self._cerrar_pendiente:
            self.destroy()

    def _estado_origen(self, numero_doc, origen):
        return lote.estado_validacion(self.owner._validaciones.get(numero_doc, {}).get(origen), origen)

    def _renderizar_resumen(self, resultados, sin_asignar, duplicados, errores_lectura, fallas=None):
        del resultados
        fallas = fallas or {}
        for item in self.tabla.get_children():
            self.tabla.delete(item)
        docs = self._documentos or lote._indice_documentos(self.df)[0]
        estadisticas = {"ok": 0, "diferencias": 0, "incompletas": 0, "sin_captura": 0, "sin_factura": 0}
        documentos_ordenados = sorted(docs, key=lambda doc: (lote._codigo(doc), doc))
        combo_values = []
        for numero_doc in documentos_ordenados:
            fila = docs[numero_doc]
            coe = _valor_fila(fila, lote.COE_COLUMNAS)
            beneficiario = _valor_fila(
                fila, ("Nombre Beneficiario del Pago", "Nombre Beneficiario de Cesion", "Nombre Beneficiario Contrato")
            )
            captura = self._estado_origen(numero_doc, "captura")
            factura = self._estado_origen(numero_doc, "factura")
            if captura == lote.FALTA:
                estadisticas["sin_captura"] += 1
            if factura == lote.FALTA:
                estadisticas["sin_factura"] += 1
            clase = lote.clasificar(captura, factura)
            if clase == "ok":
                estadisticas["ok"] += 1
            elif clase == "diferencias":
                estadisticas["diferencias"] += 1
            elif clase == "incompleta":
                estadisticas["incompletas"] += 1
            self.tabla.insert("", "end", values=(numero_doc, coe, beneficiario, captura, factura), tags=(clase,))
            combo_values.append(numero_doc)

        estadisticas["sin_asignar"] = len(sin_asignar)
        for clave, valor in estadisticas.items():
            self._contadores[clave].configure(text=str(valor))
        self.combo_doc.configure(values=combo_values)

        for item in self.tabla_sin_asignar.get_children():
            self.tabla_sin_asignar.delete(item)
        self._item_archivo.clear()
        motivos = {str(ruta): motivo for ruta, motivo in errores_lectura.items()}
        motivos.update(fallas)
        for archivo in sin_asignar:
            ruta = str(archivo.ruta)
            motivo = motivos.get(ruta, "No se encontró COE ni Nro. Doc. Interno.")
            item = self.tabla_sin_asignar.insert("", "end", values=(archivo.ruta.name, archivo.tipo, motivo))
            self._item_archivo[item] = archivo
        for duplicado in duplicados:
            logger.warning(
                "Validación en lote: se conservó %s para el documento %s; duplicado reemplazado %s",
                duplicado.conservado, duplicado.numero_doc, duplicado.reemplazado,
            )

    def _asignar_manual(self):
        seleccion = self.tabla_sin_asignar.selection()
        if not seleccion:
            messagebox.showinfo("Asignar archivo", "Seleccioná un archivo de «Sin asignar».", parent=self)
            return
        archivo = self._item_archivo[seleccion[0]]
        if str(archivo.ruta) in self._errores_lectura:
            messagebox.showwarning(
                "Archivo no leído", self._errores_lectura[str(archivo.ruta)], parent=self
            )
            return
        numero_doc = self.combo_doc.get().strip()
        if not numero_doc:
            messagebox.showinfo("Asignar archivo", "Seleccioná la liquidación correspondiente.", parent=self)
            return
        self._asignaciones_manuales[str(archivo.ruta)] = numero_doc
        self.procesar()

    def _abrir_detalle(self, _evento=None):
        seleccion = self.tabla.selection()
        if not seleccion:
            return
        numero_doc = str(self.tabla.item(seleccion[0], "values")[0]).strip()
        self.withdraw()
        self.owner.seleccionar_documento(numero_doc)
        self.owner.ver_detalle(numero_doc=numero_doc)
        self.owner.winfo_toplevel().lift()

    def _cancelar_proceso(self):
        self._cancelar.set()
        self.lbl_estado.configure(text="Cancelando al terminar el archivo actual…")

    def _cerrar(self):
        if self._procesando:
            self._cancelar.set()
            self._cerrar_pendiente = True
            self.lbl_estado.configure(text="Cancelando antes de cerrar…")
            return
        self.destroy()


def abrir_validacion_lote(owner, agregar_archivos=False):
    ventana = getattr(owner, "_ventana_validacion_lote", None)
    existente = ventana if ventana is not None and ventana.winfo_exists() else None
    if existente is not None and existente._procesando:
        messagebox.showinfo("Validar en lote", "Esperá a que termine el lote actual o cancelalo.",
                            parent=owner.winfo_toplevel())
        return
    archivos = ()
    if agregar_archivos:
        archivos = filedialog.askopenfilenames(
            parent=owner.winfo_toplevel(), title="Agregar capturas y facturas a data/validacion",
            filetypes=[("Capturas y facturas", "*.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff *.pdf"),
                       ("Todos los archivos", "*.*")],
        )
        if not archivos:
            return
    df_visible = getattr(owner, "df_tabla", owner.df_original)
    if "Numero Doc" not in df_visible.columns or df_visible.empty:
        messagebox.showinfo(
            "Validar en lote",
            "No hay liquidaciones visibles. Revisá los filtros de fecha y tipo antes de iniciar el lote.",
            parent=owner.winfo_toplevel(),
        )
        return

    def iniciar(dataframe):
        if dataframe.empty:
            messagebox.showinfo("Validar en lote", "No hay liquidaciones seleccionadas.", parent=owner.winfo_toplevel())
            return
        if existente is not None and existente.winfo_exists():
            existente.nuevo_lote(dataframe, archivos)
        else:
            owner._ventana_validacion_lote = VentanaValidacionLote(owner, dataframe, archivos)

    SelectorLiquidaciones(owner, df_visible, iniciar)
