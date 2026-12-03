"""Liberación · paso 4: totales a pagar del 067 final y mail «Pagos Glucovil» por Outlook."""

import logging
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from gui import tema as T
from gui.pantalla_liberacion import _ConTarea, _combo, _encabezado, _entrada, _leer_fecha, _texto_ruta
from gui.pantalla_netting import _boton, _moneda, _panel, _tabla
from liberacion import correo
from liberacion.config import cargar_config, guardar_config
from liberacion.totales import (
    ECHEQ, ESTADOS_PAGABLES, TRANSFERENCIA, asunto_mail, cargar_067_final, cuerpo_mail, generar_excel,
    nombre_archivo_salida, proximo_dia_habil,
)
from services import errores
from services.auditoria import APP_DATA_PATH, CARPETAS_REPORTES, buscar_reporte

logger = logging.getLogger(__name__)

VISTAS = ["Todos", "Transferencias", "E-Cheq", "No se suman"]


def _carpeta_salida():
    carpeta = Path(APP_DATA_PATH) / CARPETAS_REPORTES["067"]
    return carpeta if carpeta.parent.exists() else Path(APP_DATA_PATH)


class VentanaDestinatarios(ctk.CTkToplevel):
    """Para, CC y asunto del mail (quedan guardados en config/liberacion.json)."""

    def __init__(self, master, config, al_guardar=None):
        super().__init__(master)
        self.config = config
        self.al_guardar = al_guardar
        self.title("Destinatarios del mail")
        self.geometry("660x500")
        self.minsize(560, 480)
        self.configure(fg_color=T.FONDO)
        self.transient(master.winfo_toplevel())
        self.after(50, self.grab_set)
        mail = config.setdefault("mail", {})
        ctk.CTkLabel(self, text="Destinatarios del mail de pagos", font=T.SUBTITULO, text_color=T.TEXTO).pack(
            anchor="w", padx=20, pady=(16, 2))
        ctk.CTkLabel(self, text="Separá las direcciones con «;». Se guardan en esta PC y se usan en cada envío.",
                     font=T.NOTA, text_color=T.TEXTO_TENUE).pack(anchor="w", padx=20, pady=(0, 10))
        self.campos = {}
        for clave, titulo, alto in (("para", "Para", 70), ("cc", "CC", 90)):
            ctk.CTkLabel(self, text=titulo, font=T.ETIQUETA, text_color=T.TEXTO).pack(anchor="w", padx=20)
            caja = ctk.CTkTextbox(self, height=alto, wrap="word", fg_color=T.SUPERFICIE_HUNDIDA,
                                  border_color=T.BORDE_FUERTE, border_width=1, text_color=T.TEXTO)
            caja.insert("1.0", "; ".join(correo.separar_direcciones(mail.get(clave, ""))))
            caja.pack(fill="x", padx=20, pady=(2, 10))
            self.campos[clave] = caja
        ctk.CTkLabel(self, text="Asunto  ({fecha} = fecha de pago)", font=T.ETIQUETA, text_color=T.TEXTO).pack(
            anchor="w", padx=20)
        self.ent_asunto = _entrada(self, ancho=600, texto=mail.get("asunto") or "Pagos Glucovil {fecha}")
        self.ent_asunto.pack(anchor="w", padx=20, pady=(2, 12))
        botones = ctk.CTkFrame(self, fg_color="transparent")
        botones.pack(fill="x", padx=20, pady=(0, 16))
        _boton(botones, "Guardar", self.guardar, ancho=140, alto=36).pack(side="right")
        _boton(botones, "Cancelar", self.destroy, tipo="secundario", ancho=120, alto=36).pack(side="right", padx=8)

    def guardar(self):
        valores = {c: correo.separar_direcciones(caja.get("1.0", "end")) for c, caja in self.campos.items()}
        invalidas = [d for lista in valores.values() for d in lista if not correo.direccion_valida(d)]
        if invalidas:
            messagebox.showwarning("Destinatarios", "Estas direcciones no parecen válidas:\n\n" + "\n".join(invalidas),
                                   parent=self)
            return
        if not valores["para"]:
            messagebox.showwarning("Destinatarios", "Cargá al menos una dirección en «Para».", parent=self)
            return
        self.config["mail"] = {"para": "; ".join(valores["para"]), "cc": "; ".join(valores["cc"]),
                               "asunto": self.ent_asunto.get().strip() or "Pagos Glucovil {fecha}"}
        try:
            guardar_config(self.config)
        except OSError as exc:
            messagebox.showerror("Destinatarios", f"No se pudo guardar: {exc}", parent=self)
            return
        if self.al_guardar:
            self.al_guardar()
        self.destroy()


class PantallaLiberacionTotales(_ConTarea, ctk.CTkFrame):
    """Carga el 067 final, controla estados A/P, suma por tipo de pago y arma el mail para tesorería."""

    ETAPA_ERRORES = "Totales a pagar"

    def __init__(self, master):
        super().__init__(master)
        self.master = master
        self.configure(fg_color=T.FONDO)
        self.config = cargar_config()
        guardada = self.config.get("rutas", {}).get("067_final") or ""
        self.ruta = guardada if guardada and Path(guardada).exists() else ""
        self._manual = bool(self.ruta)
        self._buscar_reporte()
        self.totales = None
        self._avisado = None         # (ruta, fecha de modificación) del último 067 avisado
        self._procesando = False
        self._crear()

    # ------------------------------------------------------------ armado
    def _crear(self):
        _encabezado(self, "Totales a pagar",
                    "Después de limpiar las pagadas, bajá el 067 de nuevo desde BI Launch Pad (con «final» en el "
                    "nombre). La app controla que los pagos estén en A o P, suma transferencias y E-Cheq y arma el mail.")
        self._crear_log(alto=48)
        acciones = ctk.CTkFrame(self, fg_color="transparent")
        acciones.pack(side="bottom", fill="x", padx=20, pady=(0, 10))
        self.btn_mail = _boton(acciones, "✉  Enviar por mail", self.enviar_mail, ancho=200)
        self.btn_mail.pack(side="left")
        self.btn_mail.configure(state="disabled")
        _boton(acciones, "Destinatarios…", self.configurar_destinatarios, tipo="secundario", ancho=150).pack(
            side="left", padx=(12, 0))
        self.lbl_destinatarios = ctk.CTkLabel(acciones, text="", font=T.CUERPO_CHICO, text_color=T.TEXTO_SECUNDARIO,
                                              anchor="w", justify="left", wraplength=640)
        self.lbl_destinatarios.pack(side="left", padx=16)

        panel = _panel(self)
        panel.pack(fill="x", padx=20, pady=(0, 10))
        panel.grid_columnconfigure(1, weight=1)
        textos = ctk.CTkFrame(panel, fg_color="transparent")
        textos.grid(row=0, column=0, sticky="nw", padx=(18, 12), pady=(10, 2))
        ctk.CTkLabel(textos, text="Reporte 067 final", font=T.ETIQUETA, text_color=T.TEXTO, anchor="w", height=20).pack(anchor="w")
        ctk.CTkLabel(textos, text="Bajado con los pagos ya en A o P", font=T.NOTA, text_color=T.TEXTO_TENUE,
                     anchor="w", height=16).pack(anchor="w")
        self.lbl_ruta = ctk.CTkLabel(panel, text="", font=T.CUERPO_CHICO, anchor="w", justify="left", wraplength=620)
        self.lbl_ruta.grid(row=0, column=1, sticky="w")
        _boton(panel, "Elegir…", self.elegir, tipo="secundario", ancho=110, alto=32).grid(
            row=0, column=2, sticky="e", padx=18, pady=(10, 2))
        fila = ctk.CTkFrame(panel, fg_color="transparent")
        fila.grid(row=1, column=0, columnspan=3, sticky="w", padx=18, pady=(6, 12))
        ctk.CTkLabel(fila, text="Fecha de pago (asunto del mail)", font=T.ETIQUETA, text_color=T.TEXTO).pack(side="left")
        self.ent_fecha = _entrada(fila, texto=proximo_dia_habil().strftime("%d/%m/%Y"))
        self.ent_fecha.pack(side="left", padx=(8, 24))
        self.btn_calcular = _boton(fila, "Calcular totales", self.calcular, ancho=170, alto=34)
        self.btn_calcular.pack(side="left")

        tarjetas = ctk.CTkFrame(self, fg_color="transparent")
        tarjetas.pack(fill="x", padx=20, pady=(0, 10))
        for columna in range(3):
            tarjetas.grid_columnconfigure(columna, weight=1, uniform="totales")
        self.tarjetas = {}
        for columna, (clave, titulo) in enumerate(((TRANSFERENCIA, "Total a pagar por transferencia"),
                                                    (ECHEQ, "Total a pagar por E-Cheq"),
                                                    ("fuera", "No se suman (estado distinto de A / P)"))):
            marco = _panel(tarjetas)
            marco.grid(row=0, column=columna, sticky="ew", padx=(0 if columna == 0 else 6, 0 if columna == 2 else 6))
            ctk.CTkLabel(marco, text=titulo, font=T.ETIQUETA_CHICA, text_color=T.TEXTO_SECUNDARIO).pack(
                anchor="w", padx=16, pady=(12, 0))
            valor = ctk.CTkLabel(marco, text="—", font=T.VALOR_DESTACADO, text_color=T.TEXTO)
            valor.pack(anchor="w", padx=16)
            detalle = ctk.CTkLabel(marco, text="", font=T.NOTA, text_color=T.TEXTO_TENUE)
            detalle.pack(anchor="w", padx=16, pady=(0, 12))
            self.tarjetas[clave] = (marco, valor, detalle)

        lista = _panel(self)
        lista.pack(fill="both", expand=True, padx=20, pady=(0, 10))
        cabecera = ctk.CTkFrame(lista, fg_color="transparent")
        cabecera.pack(fill="x", padx=16, pady=(10, 4))
        self.lbl_resumen = ctk.CTkLabel(cabecera, text="Elegí el 067 final y calculá los totales.", font=T.ETIQUETA,
                                        text_color=T.TEXTO_SECUNDARIO, anchor="w")
        self.lbl_resumen.pack(side="left")
        self.combo_vista = _combo(cabecera, VISTAS, comando=lambda _v: self._llenar_tabla(), ancho=170)
        self.combo_vista.pack(side="right")
        columnas = ("N° X1", "ID", "Beneficiario", "Instrumento", "Estado", "Importe")
        marco, self.tabla = _tabla(lista, columnas, {"N° X1": 80, "ID": 90, "Beneficiario": 300, "Instrumento": 190,
                                                     "Estado": 150, "Importe": 150},
                                   alto=7, derecha=("Importe",), estirar=("Beneficiario",))
        self.tabla.tag_configure("fuera", background=T.AVISO_FONDO, foreground=T.AVISO)
        marco.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        self._refrescar()

    # ------------------------------------------------------------ archivo
    def _buscar_reporte(self):
        if not self._manual:
            self.ruta = str(buscar_reporte(APP_DATA_PATH, "067", final=True) or "")

    def al_mostrar(self):
        self.config = cargar_config()
        if self._procesando:
            return
        anterior = self.ruta
        self._buscar_reporte()
        self._refrescar()
        if self.ruta and (self.totales is None or self.ruta != anterior or self._cambio_archivo()):
            self.calcular()

    def _marca(self):
        try:
            return self.ruta, Path(self.ruta).stat().st_mtime_ns
        except OSError:
            return self.ruta, None

    def _cambio_archivo(self):
        return self._avisado is not None and self._avisado != self._marca()

    def elegir(self):
        carpeta = Path(self.ruta).parent if self.ruta else _carpeta_salida()
        ruta = filedialog.askopenfilename(
            title="Elegir el 067 final", initialdir=str(carpeta) if carpeta.exists() else None,
            filetypes=[("Excel", "*.xlsx *.xlsm *.xlsb *.xls"), ("CSV", "*.csv"), ("Todos", "*.*")])
        if ruta:
            self.ruta = ruta
            self._manual = True
            self.config.setdefault("rutas", {})["067_final"] = ruta
            try:
                guardar_config(self.config)
            except OSError:
                logger.exception("No se pudo guardar la ruta del 067 final")
            self._refrescar()
            self.calcular()

    def _refrescar(self):
        _texto_ruta(self.lbl_ruta, self.ruta,
                    "Sin elegir: guardá el 067 en data/liberación con «final» en el nombre (ej. 067_FINAL.xlsx)")
        mail = self.config.get("mail", {})
        para = correo.separar_direcciones(mail.get("para"))
        cc = correo.separar_direcciones(mail.get("cc"))
        if para:
            texto = f"Para: {'; '.join(para)}" + (f"   ·   CC: {len(cc)} dirección(es)" if cc else "")
            self.lbl_destinatarios.configure(text=texto, text_color=T.TEXTO_SECUNDARIO)
        else:
            self.lbl_destinatarios.configure(text="Todavía no hay destinatarios: configuralos en «Destinatarios…».",
                                             text_color=T.AVISO)

    # ------------------------------------------------------------ cálculo
    def calcular(self):
        if self._procesando:
            return
        if not self.ruta:
            messagebox.showwarning("Totales a pagar", "Elegí el 067 final.")
            return
        ruta = self.ruta
        self._set_procesando(True)
        self._agregar_log(f"Leyendo {Path(ruta).name}…")
        self._iniciar_tarea(lambda _p: cargar_067_final(ruta), self._terminar, self._fallar)

    def _fallar(self, mensaje):
        self._set_procesando(False)
        self.totales = None
        self._agregar_log(f"Error: {mensaje}")
        self.lbl_resumen.configure(text=mensaje, text_color=T.ERROR)
        messagebox.showerror("Totales a pagar", mensaje)
        self._pintar()

    def _terminar(self, totales):
        self._set_procesando(False)
        self.totales = totales
        errores.anotar_en_segundo_plano(errores.de_totales(totales, self.config.get("estados", {})))
        self._pintar()
        transf, echeq = totales.de_tipo(TRANSFERENCIA), totales.de_tipo(ECHEQ)
        texto = (f"{len(totales.pagos)} renglones  ·  transferencias {_moneda(totales.total(TRANSFERENCIA))} "
                 f"({len(transf)})  ·  E-Cheq {_moneda(totales.total(ECHEQ))} ({len(echeq)})")
        self._agregar_log(texto)
        marca = self._marca()
        if marca != self._avisado:
            self._avisado = marca
            self.after(100, self._mostrar_avisos)

    def _mostrar_avisos(self):
        totales = self.totales
        if totales is None:
            return
        estados = self.config.get("estados", {})
        fuera = totales.estado_distinto
        if fuera:
            renglones = [f"•  X1 {p.n_x1}  ·  ID {p.id}  ·  {p.beneficiario[:34]}  ·  {_moneda(p.importe)}  ·  "
                         f"estado {p.estado} ({estados.get(p.estado, 'sin descripción')})" for p in fuera[:15]]
            if len(fuera) > 15:
                renglones.append(f"… y {len(fuera) - 15} más (ver «No se suman» en la tabla)")
            messagebox.showwarning(
                "Pagos que no están en A ni P",
                f"{len(fuera)} pago(s) del 067 no están en estado A ni P y NO se suman en los totales:\n\n"
                + "\n".join(renglones) + "\n\nRevisalos en E1 antes de mandar el mail.")
        otros = totales.tipo_desconocido
        if otros:
            messagebox.showwarning(
                "Instrumento de pago desconocido",
                f"{len(otros)} pago(s) en A/P no son transferencia ni E-Cheq y no se suman:\n\n"
                + "\n".join(f"•  X1 {p.n_x1}  ·  {p.nombre_instrumento or '(vacío)'}  ·  {_moneda(p.importe)}"
                            for p in otros[:15]))
        if totales.solo_transferencias:
            messagebox.showinfo(
                "Solo transferencias",
                "En este 067 no hay pagos con E-Cheq: solo transferencias por "
                f"{_moneda(totales.total(TRANSFERENCIA))}.\n\nEl mail va a llevar solo el total por transferencia.")
        elif totales.solo_echeq:
            messagebox.showinfo(
                "Solo E-Cheq",
                f"En este 067 no hay transferencias: solo E-Cheq por {_moneda(totales.total(ECHEQ))}.")
        elif not totales.sumados:
            messagebox.showwarning("Totales a pagar", "No hay pagos en A o P para sumar.")

    def _pintar(self):
        totales = self.totales
        for clave, (marco, valor, detalle) in self.tarjetas.items():
            marco.configure(border_color=T.BORDE, border_width=1)
            valor.configure(text="—", text_color=T.TEXTO)
            detalle.configure(text="")
        if totales is None:
            self.btn_mail.configure(state="disabled")
            self.tabla.delete(*self.tabla.get_children())
            return
        for tipo in (TRANSFERENCIA, ECHEQ):
            marco, valor, detalle = self.tarjetas[tipo]
            pagos = totales.de_tipo(tipo)
            valor.configure(text=_moneda(totales.total(tipo)), text_color=T.OK if pagos else T.TEXTO_TENUE)
            detalle.configure(text=f"{len(pagos)} renglón(es) en A / P" if pagos else "No hay pagos de este tipo")
            if pagos:
                marco.configure(border_color=T.OK, border_width=2)
        marco, valor, detalle = self.tarjetas["fuera"]
        fuera = totales.estado_distinto + totales.tipo_desconocido
        if fuera:
            estados = sorted({p.estado for p in totales.estado_distinto})
            valor.configure(text=_moneda(sum(p.importe for p in fuera)), text_color=T.AVISO)
            detalle.configure(text=f"{len(fuera)} renglón(es)" + (f" · estado {', '.join(estados)}" if estados else ""))
            marco.configure(border_color=T.AVISO, border_width=2)
        else:
            valor.configure(text="Ninguno", text_color=T.OK)
            detalle.configure(text="Todos los pagos están en A o P")
        self.lbl_resumen.configure(
            text=f"{Path(totales.archivo).name}  ·  {len(totales.pagos)} renglones  ·  "
                 f"{len(totales.sumados)} sumados", text_color=T.TEXTO)
        self.btn_mail.configure(state="normal" if totales.sumados else "disabled")
        self._llenar_tabla()

    def _llenar_tabla(self):
        self.tabla.delete(*self.tabla.get_children())
        if self.totales is None:
            return
        vista = self.combo_vista.get()
        estados = self.config.get("estados", {})
        sumados = {id(p) for p in self.totales.sumados}
        for n, pago in enumerate(self.totales.pagos):
            suma = id(pago) in sumados
            if vista == "Transferencias" and not (suma and pago.tipo == TRANSFERENCIA):
                continue
            if vista == "E-Cheq" and not (suma and pago.tipo == ECHEQ):
                continue
            if vista == "No se suman" and suma:
                continue
            descripcion = estados.get(pago.estado, "")
            estado = f"{pago.estado} · {descripcion}" if descripcion else pago.estado
            if pago.estado in ESTADOS_PAGABLES and not suma:
                estado += " · no se suma"
            tag = "fuera" if not suma else ("par" if n % 2 == 0 else "impar")
            self.tabla.insert("", "end", tags=(tag,), values=(
                pago.n_x1, pago.id, pago.beneficiario, pago.nombre_instrumento, estado, _moneda(pago.importe)))

    # ------------------------------------------------------------ mail
    def configurar_destinatarios(self):
        VentanaDestinatarios(self, self.config, al_guardar=self._refrescar)

    def enviar_mail(self):
        totales = self.totales
        if totales is None or not totales.sumados:
            return
        try:
            fecha_pago = _leer_fecha(self.ent_fecha.get(), "Fecha de pago")
        except ValueError as exc:
            messagebox.showwarning("Enviar por mail", str(exc))
            return
        mail = self.config.get("mail", {})
        if not correo.separar_direcciones(mail.get("para")):
            if messagebox.askyesno("Enviar por mail", "Todavía no configuraste los destinatarios. ¿Configurarlos ahora?"):
                self.configurar_destinatarios()
            return
        if totales.estado_distinto and not messagebox.askyesno(
                "Enviar por mail",
                f"Hay {len(totales.estado_distinto)} pago(s) que no están en A ni P y no se suman.\n\n"
                "¿Armar el mail igual, solo con los pagos en A y P?"):
            return
        try:
            salida = generar_excel(totales, _carpeta_salida() / nombre_archivo_salida(fecha_pago))
        except PermissionError:
            messagebox.showerror("Enviar por mail", "No se pudo guardar el Excel con los totales: está abierto. "
                                                    "Cerralo y probá de nuevo.")
            return
        except Exception as exc:
            logger.exception("No se pudo generar el Excel del 067 final")
            errores.anotar_en_segundo_plano([errores.de_mensaje(
                errores.LIBERACION, "Totales a pagar", f"No se pudo generar el Excel con los totales: {exc}",
                tipo=errores.ERROR_APP, archivo=totales.archivo)])
            messagebox.showerror("Enviar por mail", f"No se pudo generar el Excel con los totales:\n{exc}")
            return
        self._agregar_log(f"Excel con totales: {salida}")
        asunto = asunto_mail(mail.get("asunto"), fecha_pago)
        texto, html = cuerpo_mail(totales, datetime.now())
        try:
            abierto = correo.abrir_mail(mail.get("para"), mail.get("cc"), asunto, texto, html, salida,
                                        Path(salida).parent)
        except Exception as exc:
            logger.exception("No se pudo abrir el mail")
            errores.anotar_en_segundo_plano([errores.de_mensaje(
                errores.LIBERACION, "Totales a pagar", f"No se pudo abrir el mail en Outlook: {exc}",
                tipo=errores.ERROR_APP)])
            messagebox.showerror("Enviar por mail", f"No se pudo abrir el mail:\n{exc}\n\nEl Excel quedó en:\n{salida}")
            return
        if abierto == "outlook":
            self._agregar_log(f"Mail «{asunto}» abierto en Outlook: revisalo y apretá Enviar.")
        else:
            self._agregar_log(f"Outlook clásico no disponible: se abrió el borrador {Path(abierto).name}.")

    def _set_procesando(self, activo):
        self._procesando = activo
        self.master.bloquear_navegacion(activo)
        estado = "disabled" if activo else "normal"
        self.btn_calcular.configure(state=estado)
        if activo:
            self.btn_mail.configure(state="disabled")
        self._barra(activo)
