"""Centro de auditoría, dashboard ejecutivo e indicador de ahorro."""

import csv
import logging
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from tkinter import filedialog, messagebox, ttk

import customtkinter as ctk
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure

from gui import tema as T
from services.auditoria_ejecuciones import (
    calcular_ahorro,
    cargar_config_ahorro,
    cargar_ejecuciones,
    exportar_kpi,
    guardar_config_ahorro,
    registrar_error_log,
)

logger = logging.getLogger(__name__)


def _numero(valor):
    try:
        return float(valor or 0)
    except (TypeError, ValueError):
        return 0.0


def _evento(fila):
    try:
        return datetime.fromisoformat(str(fila.get("timestamp", "")))
    except ValueError:
        try:
            return datetime.strptime(str(fila.get("fecha", "")), "%Y-%m-%d")
        except ValueError:
            return None


def _numero_legible(valor, decimales=0):
    return f"{valor:,.{decimales}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _titulo(master, titulo, descripcion):
    ctk.CTkLabel(master, text=titulo, font=T.TITULO_PANTALLA, text_color=T.TEXTO).pack(anchor="w", padx=18, pady=(12, 0))
    ctk.CTkLabel(master, text=descripcion, font=T.CUERPO, text_color=T.TEXTO_SECUNDARIO).pack(
        anchor="w", padx=18, pady=(0, 10)
    )


def _panel(master):
    return ctk.CTkFrame(master, fg_color=T.SUPERFICIE, corner_radius=T.RADIO_PANEL, border_width=1, border_color=T.BORDE)


def _tarjetas(master, valores, columnas=4):
    marco = ctk.CTkFrame(master, fg_color="transparent")
    for columna in range(columnas):
        marco.grid_columnconfigure(columna, weight=1, uniform="kpi")
    for indice, (titulo, valor, detalle) in enumerate(valores):
        tarjeta = _panel(marco)
        tarjeta.grid(row=indice // columnas, column=indice % columnas, sticky="nsew", padx=5, pady=5)
        ctk.CTkLabel(tarjeta, text=titulo, font=T.ETIQUETA_CHICA, text_color=T.TEXTO_SECUNDARIO).pack(
            anchor="w", padx=14, pady=(12, 4)
        )
        ctk.CTkLabel(tarjeta, text=str(valor), font=T.VALOR_DESTACADO, text_color=T.PRIMARIO).pack(
            anchor="w", padx=14
        )
        if detalle:
            ctk.CTkLabel(tarjeta, text=detalle, font=T.NOTA, text_color=T.TEXTO_TENUE).pack(
                anchor="w", padx=14, pady=(2, 12)
            )
        else:
            ctk.CTkFrame(tarjeta, height=8, fg_color="transparent").pack()
    return marco


def _figura(master, titulo, columnas=1):
    panel = _panel(master)
    ctk.CTkLabel(panel, text=titulo, font=T.ETIQUETA, text_color=T.TEXTO).pack(anchor="w", padx=12, pady=(10, 0))
    figura = Figure(figsize=(5.4 if columnas == 1 else 10.5, 2.7), dpi=90, facecolor=T.SUPERFICIE)
    ejes = figura.subplots(1, columnas) if columnas > 1 else figura.subplots()
    lienzo = FigureCanvasTkAgg(figura, master=panel)
    lienzo.get_tk_widget().pack(fill="both", expand=True, padx=6, pady=(0, 8))
    return panel, figura, ejes, lienzo


def _estilizar_eje(eje):
    eje.set_facecolor(T.SUPERFICIE)
    eje.tick_params(colors=T.TEXTO_SECUNDARIO, labelsize=8)
    for borde in eje.spines.values():
        borde.set_color(T.BORDE)
    eje.grid(axis="y", color=T.BORDE, linewidth=0.6, alpha=0.75)
    eje.set_axisbelow(True)


class PantallaCentroAuditoria(ctk.CTkFrame):
    def __init__(self, master):
        super().__init__(master, fg_color=T.FONDO)
        self.master = master
        self._filas_visibles = []
        _titulo(self, "Centro de Auditoría", "Historial compartido de ejecuciones de Control, Netting y Liberación.")

        self.marco_tarjetas = _tarjetas(self, [], 4)
        self.marco_tarjetas.pack(fill="x", padx=12, pady=(0, 8))

        filtros = _panel(self)
        self.filtros = filtros
        filtros.pack(fill="x", padx=18, pady=(0, 8))
        ctk.CTkLabel(filtros, text="Fecha desde", font=T.ETIQUETA_CHICA, text_color=T.TEXTO_SECUNDARIO).pack(
            side="left", padx=(12, 4), pady=10
        )
        self.fecha_desde = ctk.CTkEntry(filtros, width=120, placeholder_text="dd/mm/aaaa")
        self.fecha_desde.pack(side="left", padx=(0, 10))
        ctk.CTkLabel(filtros, text="Fecha hasta", font=T.ETIQUETA_CHICA, text_color=T.TEXTO_SECUNDARIO).pack(
            side="left", padx=(4, 4)
        )
        self.fecha_hasta = ctk.CTkEntry(filtros, width=120, placeholder_text="dd/mm/aaaa")
        self.fecha_hasta.pack(side="left", padx=(0, 10))
        self.filtro_usuario = ctk.CTkOptionMenu(filtros, values=["Todos"], width=145)
        self.filtro_usuario.pack(side="left", padx=5)
        self.filtro_equipo = ctk.CTkOptionMenu(filtros, values=["Todos"], width=145)
        self.filtro_equipo.pack(side="left", padx=5)
        self.filtro_modulo = ctk.CTkOptionMenu(filtros, values=["Todos", "CONTROL", "NETTING", "LIBERACION"], width=145)
        self.filtro_modulo.pack(side="left", padx=5)
        ctk.CTkButton(
            filtros, text="Aplicar filtros", width=120, command=self.actualizar_datos,
            fg_color=T.PRIMARIO, hover_color=T.PRIMARIO_HOVER,
        ).pack(side="right", padx=12)

        panel_tabla = _panel(self)
        panel_tabla.pack(fill="both", expand=True, padx=18, pady=(0, 8))
        tabla_marco = ctk.CTkFrame(panel_tabla, fg_color="transparent")
        tabla_marco.pack(fill="both", expand=True, padx=8, pady=8)
        columnas = ("fecha", "hora", "usuario", "equipo", "modulo", "resultado")
        self.tabla = ttk.Treeview(tabla_marco, columns=columnas, show="headings", selectmode="browse", height=7)
        for clave, etiqueta, ancho in (
            ("fecha", "Fecha", 110), ("hora", "Hora", 80), ("usuario", "Usuario", 160),
            ("equipo", "Equipo", 150), ("modulo", "Módulo", 130), ("resultado", "Resultado", 100),
        ):
            self.tabla.heading(clave, text=etiqueta)
            self.tabla.column(clave, width=ancho, stretch=clave in ("usuario", "equipo"))
        self.tabla.pack(side="left", fill="both", expand=True)
        barra = ttk.Scrollbar(tabla_marco, orient="vertical", command=self.tabla.yview)
        self.tabla.configure(yscrollcommand=barra.set)
        barra.pack(side="right", fill="y")
        acciones = ctk.CTkFrame(panel_tabla, fg_color="transparent")
        acciones.pack(fill="x", padx=10, pady=(0, 8))
        ctk.CTkButton(
            acciones, text="Ver detalle", command=self.ver_detalle, width=130,
            fg_color=T.SECUNDARIO, hover_color=T.SECUNDARIO_HOVER, text_color=T.TEXTO_SOBRE_SECUNDARIO,
        ).pack(side="right")

        graficos = ctk.CTkFrame(self, fg_color="transparent")
        graficos.pack(fill="x", padx=14, pady=(0, 10))
        self.grafico_usuario = _figura(graficos, "Ejecuciones por usuario")[1:]
        self.grafico_modulo = _figura(graficos, "Ejecuciones por módulo")[1:]
        graficos.winfo_children()[0].pack(side="left", fill="both", expand=True, padx=4)
        graficos.winfo_children()[1].pack(side="left", fill="both", expand=True, padx=4)
        self.actualizar_datos()

    def actualizar_datos(self):
        try:
            filas = cargar_ejecuciones()
        except (OSError, csv.Error) as exc:
            logger.exception("No se pudo actualizar Centro de Auditoría")
            registrar_error_log(f"ERROR al leer el Centro de Auditoría: {exc}")
            messagebox.showerror("Centro de Auditoría", str(exc), parent=self)
            filas = []
        hoy = date.today()
        inicio_semana = hoy - timedelta(days=hoy.weekday())
        inicio_mes = hoy.replace(day=1)
        eventos = [(fila, _evento(fila)) for fila in filas]
        self.marco_tarjetas.destroy()
        self.marco_tarjetas = _tarjetas(self, [
            ("Ejecuciones hoy", sum(fecha is not None and fecha.date() == hoy for _, fecha in eventos), ""),
            ("Ejecuciones semana", sum(fecha is not None and fecha.date() >= inicio_semana for _, fecha in eventos), ""),
            ("Ejecuciones mes", sum(fecha is not None and fecha.date() >= inicio_mes for _, fecha in eventos), ""),
            ("Ejecuciones totales", len(filas), ""),
        ], 4)
        self.marco_tarjetas.pack(fill="x", padx=12, pady=(0, 8), before=self.filtros)

        usuarios = sorted({str(f.get("usuario_windows", "")) for f in filas if f.get("usuario_windows")})
        equipos = sorted({str(f.get("nombre_pc", "")) for f in filas if f.get("nombre_pc")})
        self.filtro_usuario.configure(values=["Todos"] + usuarios)
        self.filtro_equipo.configure(values=["Todos"] + equipos)
        if self.filtro_usuario.get() not in ["Todos"] + usuarios:
            self.filtro_usuario.set("Todos")
        if self.filtro_equipo.get() not in ["Todos"] + equipos:
            self.filtro_equipo.set("Todos")

        try:
            desde = _leer_fecha_filtro(self.fecha_desde.get())
            hasta = _leer_fecha_filtro(self.fecha_hasta.get())
        except ValueError as exc:
            messagebox.showwarning("Filtros", str(exc), parent=self)
            return
        filtradas = []
        for fila, fecha in eventos:
            if fecha is None:
                continue
            if desde and fecha.date() < desde or hasta and fecha.date() > hasta:
                continue
            if self.filtro_usuario.get() != "Todos" and fila.get("usuario_windows") != self.filtro_usuario.get():
                continue
            if self.filtro_equipo.get() != "Todos" and fila.get("nombre_pc") != self.filtro_equipo.get():
                continue
            if self.filtro_modulo.get() != "Todos" and fila.get("modulo") != self.filtro_modulo.get():
                continue
            filtradas.append((fila, fecha))
        self._filas_visibles = [fila for fila, _ in filtradas]
        self.tabla.delete(*self.tabla.get_children())
        for indice, (fila, fecha) in enumerate(reversed(filtradas)):
            self.tabla.insert(
                "", "end", iid=str(indice),
                values=(fecha.strftime("%d/%m/%Y"), fila.get("hora", fecha.strftime("%H:%M:%S")),
                        fila.get("usuario_windows", ""), fila.get("nombre_pc", ""),
                        fila.get("modulo", ""), fila.get("resultado", "")),
            )
        self._pintar_grafico(self.grafico_usuario, Counter(f.get("usuario_windows", "Sin usuario") for f in self._filas_visibles))
        self._pintar_grafico(self.grafico_modulo, Counter(f.get("modulo", "Sin módulo") for f in self._filas_visibles))

    @staticmethod
    def _pintar_grafico(grafico, conteo):
        figura, eje, lienzo = grafico
        eje.clear()
        _estilizar_eje(eje)
        valores = conteo.most_common(10)
        if valores:
            eje.barh([v[0] for v in reversed(valores)], [v[1] for v in reversed(valores)], color=T.PRIMARIO)
            eje.set_xlabel("Ejecuciones", color=T.TEXTO_SECUNDARIO, fontsize=8)
        else:
            eje.text(0.5, 0.5, "Sin ejecuciones", ha="center", va="center", color=T.TEXTO_SECUNDARIO)
        figura.tight_layout()
        lienzo.draw_idle()

    def ver_detalle(self):
        seleccion = self.tabla.selection()
        if not seleccion:
            messagebox.showinfo("Ver detalle", "Seleccioná una ejecución de la tabla.", parent=self)
            return
        indice = len(self._filas_visibles) - 1 - int(seleccion[0])
        fila = self._filas_visibles[indice]
        campos = (
            ("Fecha", fila.get("fecha")), ("Hora", fila.get("hora")),
            ("Usuario", fila.get("usuario_windows")), ("Usuario de sesión", fila.get("usuario_login")),
            ("Equipo", fila.get("nombre_pc")), ("Módulo", fila.get("modulo")),
            ("Duración (segundos)", fila.get("duracion_segundos")),
            ("Cantidad procesada", fila.get("cantidad_procesada")),
            ("Resultado", fila.get("resultado")), ("Observaciones", fila.get("observaciones")),
        )
        ventana = ctk.CTkToplevel(self)
        ventana.title("Detalle de ejecución")
        ventana.configure(fg_color=T.FONDO)
        ventana.geometry("640x430")
        ventana.transient(self)
        caja = ctk.CTkTextbox(ventana, wrap="word")
        caja.pack(fill="both", expand=True, padx=16, pady=16)
        caja.insert("1.0", "\n".join(f"{nombre}: {valor or '—'}" for nombre, valor in campos))
        caja.configure(state="disabled")
        ctk.CTkButton(ventana, text="Cerrar", command=ventana.destroy, width=110).pack(pady=(0, 14))


def _leer_fecha_filtro(texto):
    texto = str(texto or "").strip()
    if not texto:
        return None
    for formato in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(texto, formato).date()
        except ValueError:
            pass
    raise ValueError(f"Fecha inválida: {texto}. Usá dd/mm/aaaa.")


class PantallaDashboard(ctk.CTkFrame):
    def __init__(self, master):
        super().__init__(master, fg_color=T.FONDO)
        self.master = master
        _titulo(self, "Dashboard Ejecutivo", "Indicadores actualizados desde las ejecuciones auditadas de la aplicación.")
        self.contenido = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self.contenido.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        self.marco_tarjetas = _tarjetas(self.contenido, [], 4)
        self.marco_tarjetas.pack(fill="x")
        self.indicadores = _panel(self.contenido)
        self.indicadores.pack(fill="x", padx=5, pady=5)
        self.graficos_frame = ctk.CTkFrame(self.contenido, fg_color="transparent")
        self.graficos_frame.pack(fill="both", expand=True)
        self.evolucion = _figura(self.graficos_frame, "Evolución de transferencias, eCheq y liberaciones", 3)
        self.procesos = _figura(self.graficos_frame, "Procesos por usuario y por día", 2)
        self.evolucion[0].pack(fill="x", padx=5, pady=5)
        self.procesos[0].pack(fill="x", padx=5, pady=5)
        self.actualizar_datos()

    def actualizar_datos(self):
        try:
            filas = cargar_ejecuciones()
        except (OSError, csv.Error) as exc:
            logger.exception("No se pudo actualizar el Dashboard Ejecutivo")
            registrar_error_log(f"ERROR al leer el Dashboard Ejecutivo: {exc}")
            messagebox.showerror("Dashboard Ejecutivo", str(exc), parent=self)
            filas = []
        ahora = date.today()
        lunes = ahora - timedelta(days=ahora.weekday())
        lunes_anterior = lunes - timedelta(days=7)
        mes = ahora.replace(day=1)
        liberaciones = [f for f in filas if f.get("modulo") == "LIBERACION"]

        def suma(desde, hasta=None, campo="monto_liberado"):
            return sum(_numero(f.get(campo)) for f in liberaciones if (fecha := _evento(f)) is not None
                       and desde <= fecha.date() and (hasta is None or fecha.date() < hasta))

        def cuenta(desde, hasta=None):
            return sum(1 for f in filas if (fecha := _evento(f)) is not None
                       and desde <= fecha.date() and (hasta is None or fecha.date() < hasta))

        semana_actual = suma(lunes)
        semana_anterior = suma(lunes_anterior, lunes)
        diferencia = ((semana_actual - semana_anterior) / abs(semana_anterior) * 100) if semana_anterior else None
        tendencia = "➡ Estable" if diferencia is None or abs(diferencia) < 1 else (
            f"📈 Crecimiento {diferencia:+.1f}%" if diferencia > 0 else f"📉 Caída {diferencia:+.1f}%"
        )
        total_controladas = sum(_numero(f.get("liquidaciones_controladas")) for f in filas if f.get("modulo") == "CONTROL")
        total_observadas = sum(_numero(f.get("liquidaciones_observadas")) for f in filas if f.get("modulo") == "CONTROL")
        total_docs = sum(_numero(f.get("documentos_procesados")) for f in filas)
        transferencias = sum(_numero(f.get("transferencias_generadas")) for f in liberaciones)
        echeq = sum(_numero(f.get("echeq_generados")) for f in liberaciones)
        monto_transferencias = sum(_numero(f.get("monto_transferencias")) for f in liberaciones)
        monto_echeq = sum(_numero(f.get("monto_echeq")) for f in liberaciones)
        monto_liberado = sum(_numero(f.get("monto_liberado")) for f in liberaciones)
        self.marco_tarjetas.destroy()
        self.marco_tarjetas = _tarjetas(self.contenido, [
            ("Liquidaciones procesadas", _numero_legible(total_docs), "Todas las etapas"),
            ("Liquidaciones controladas", _numero_legible(total_controladas), "Resultado CONTROL MACRO"),
            ("Liquidaciones observadas", _numero_legible(total_observadas), "Resultado CONTROL MANUAL"),
            ("Transferencias generadas", _numero_legible(transferencias), "Reportadas por Liberación"),
            ("eCheq generados", _numero_legible(echeq), "Reportados por Liberación"),
            ("Monto transferencias", f"$ {_numero_legible(monto_transferencias, 2)}", ""),
            ("Monto eCheq", f"$ {_numero_legible(monto_echeq, 2)}", ""),
            ("Monto total liberado", f"$ {_numero_legible(monto_liberado, 2)}", ""),
        ], 4)
        self.marco_tarjetas.pack(fill="x", before=self.indicadores)
        ejecuciones = [
            ("Hoy", cuenta(ahora)),
            ("Semana actual", cuenta(lunes)),
            ("Mes actual", cuenta(mes)),
            ("Total semana actual", f"$ {_numero_legible(semana_actual, 2)}"),
            ("Total semana anterior", f"$ {_numero_legible(semana_anterior, 2)}"),
            ("Diferencia", "Sin base" if diferencia is None else f"{diferencia:+.1f}%"),
            ("Tendencia", tendencia),
        ]
        for widget in self.indicadores.winfo_children():
            widget.destroy()
        ctk.CTkLabel(self.indicadores, text="RESUMEN EJECUTIVO", font=T.SUBTITULO, text_color=T.TEXTO).pack(
            anchor="w", padx=14, pady=(10, 2)
        )
        usuario_activo = Counter(f.get("usuario_windows", "Sin usuario") for f in filas).most_common(1)
        usuario = usuario_activo[0][0] if usuario_activo else "Sin datos"
        ctk.CTkLabel(
            self.indicadores,
            text=(
                f"Total liberado hoy: $ {_numero_legible(suma(ahora, ahora + timedelta(days=1)), 2)}   ·   "
                f"semana: $ {_numero_legible(semana_actual, 2)}   ·   mes: $ {_numero_legible(suma(mes), 2)}\n"
                f"Usuario más activo: {usuario}   ·   Procesos ejecutados: {len(filas)}   ·   "
                f"Documentos procesados: {_numero_legible(total_docs)}"
            ),
            font=T.CUERPO, text_color=T.TEXTO_SECUNDARIO, justify="left",
        ).pack(anchor="w", padx=14, pady=(0, 8))
        ctk.CTkLabel(
            self.indicadores,
            text=(
                f"Indicadores de liberación — Hoy: $ {_numero_legible(suma(ahora, ahora + timedelta(days=1)), 2)}   "
                f"Semana: $ {_numero_legible(semana_actual, 2)}   Mes: $ {_numero_legible(suma(mes), 2)}   "
                f"·  Promedio diario del mes: $ {_numero_legible(suma(mes) / max(1, ahora.day), 2)}   "
                f"Máximo: $ {_numero_legible(self._extremo_diario(liberaciones, mes, ahora, max), 2)}   "
                f"Mínimo: $ {_numero_legible(self._extremo_diario(liberaciones, mes, ahora, min), 2)}\n"
                + "   ·   ".join(f"{clave}: {valor}" for clave, valor in ejecuciones)
            ),
            font=T.CUERPO_CHICO, text_color=T.TEXTO_SECUNDARIO, justify="left", wraplength=1080,
        ).pack(anchor="w", padx=14, pady=(0, 12))

        self._pintar_evolucion(liberaciones)
        self._pintar_procesos(filas)

    @staticmethod
    def _extremo_diario(filas, desde, hoy, funcion):
        dias = defaultdict(float)
        fecha = desde
        while fecha <= hoy:
            dias[fecha] = 0.0
            fecha += timedelta(days=1)
        for fila in filas:
            fecha = _evento(fila)
            if fecha and desde <= fecha.date() <= hoy:
                dias[fecha.date()] += _numero(fila.get("monto_liberado"))
        valores = list(dias.values())
        return funcion(valores) if valores else 0

    def _pintar_evolucion(self, filas):
        _, figura, ejes, lienzo = self.evolucion
        for eje in ejes:
            eje.clear()
            _estilizar_eje(eje)
        por_mes = defaultdict(lambda: [0.0, 0.0, 0.0])
        for fila in filas:
            fecha = _evento(fila)
            if not fecha:
                continue
            mes = fecha.strftime("%Y-%m")
            por_mes[mes][0] += _numero(fila.get("monto_transferencias"))
            por_mes[mes][1] += _numero(fila.get("monto_echeq"))
            por_mes[mes][2] += _numero(fila.get("monto_liberado"))
        claves = sorted(por_mes)[-12:]
        series = (
            ("Transferencias", 0, T.SERIE_TOTAL), ("eCheq", 1, T.SERIE_MANUAL),
            ("Liberaciones", 2, T.PRIMARIO),
        )
        for eje, (nombre, indice, color) in zip(ejes, series):
            if claves:
                eje.plot(claves, [por_mes[k][indice] for k in claves], marker="o", color=color, linewidth=2)
                eje.set_title(nombre, fontsize=9, color=T.TEXTO_SECUNDARIO)
                eje.tick_params(axis="x", rotation=45)
            else:
                eje.text(0.5, 0.5, "Sin datos", ha="center", va="center", transform=eje.transAxes)
        figura.tight_layout()
        lienzo.draw_idle()

    def _pintar_procesos(self, filas):
        _, figura, ejes, lienzo = self.procesos
        for eje in ejes:
            eje.clear()
            _estilizar_eje(eje)
        usuarios = Counter(f.get("usuario_windows", "Sin usuario") for f in filas)
        dias = Counter(fecha.date().isoformat() for f in filas if (fecha := _evento(f)))
        valores_por_eje = (usuarios.most_common(10), sorted(dias.items())[-14:])
        for eje, valores, titulo in zip(ejes, valores_por_eje, ("Procesos por usuario", "Procesos por día")):
            if valores:
                eje.bar([v[0] for v in valores], [v[1] for v in valores], color=T.PRIMARIO)
                eje.set_title(titulo, fontsize=9, color=T.TEXTO_SECUNDARIO)
                eje.tick_params(axis="x", rotation=30)
            else:
                eje.text(0.5, 0.5, "Sin datos", ha="center", va="center", transform=eje.transAxes)
        figura.tight_layout()
        lienzo.draw_idle()


class PantallaAhorro(ctk.CTkFrame):
    PERIODOS = ("Últimos 7 días", "Últimos 30 días", "Últimos 90 días", "Año actual", "Histórico completo")

    def __init__(self, master):
        super().__init__(master, fg_color=T.FONDO)
        self.master = master
        _titulo(self, "Indicador de Ahorro Operacional", "Estimación calculada desde la duración real y el historial de ejecuciones.")
        self.contenido = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self.contenido.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        configuracion = _panel(self.contenido)
        configuracion.pack(fill="x", padx=5, pady=5)
        self.entradas_tiempo = {}
        for modulo, nombre in (("CONTROL", "Control"), ("NETTING", "Netting"), ("LIBERACION", "Liberación")):
            ctk.CTkLabel(configuracion, text=f"Tiempo manual {nombre} (minutos)", font=T.ETIQUETA_CHICA,
                         text_color=T.TEXTO_SECUNDARIO).pack(side="left", padx=(12, 4), pady=10)
            entrada = ctk.CTkEntry(configuracion, width=65)
            entrada.pack(side="left", padx=(0, 10))
            self.entradas_tiempo[modulo] = entrada
        ctk.CTkButton(
            configuracion, text="Guardar tiempos", command=self.guardar_tiempos, width=130,
            fg_color=T.SECUNDARIO, hover_color=T.SECUNDARIO_HOVER, text_color=T.TEXTO_SOBRE_SECUNDARIO,
        ).pack(side="right", padx=12)
        barra = ctk.CTkFrame(self.contenido, fg_color="transparent")
        barra.pack(fill="x", padx=5, pady=5)
        self.filtro_periodo = ctk.CTkOptionMenu(barra, values=list(self.PERIODOS), command=lambda _: self.actualizar_datos(),
                                                width=190)
        self.filtro_periodo.set("Últimos 30 días")
        self.filtro_periodo.pack(side="left")
        ctk.CTkButton(
            barra, text="Exportar KPI", command=self.exportar, width=130,
            fg_color=T.PRIMARIO, hover_color=T.PRIMARIO_HOVER,
        ).pack(side="right")
        self.marco_tarjetas = _tarjetas(self.contenido, [], 3)
        self.marco_tarjetas.pack(fill="x")
        self.tabla_usuarios = _panel(self.contenido)
        self.tabla_usuarios.pack(fill="x", padx=5, pady=5)
        ctk.CTkLabel(self.tabla_usuarios, text="Ahorro por usuario", font=T.SUBTITULO, text_color=T.TEXTO).pack(
            anchor="w", padx=12, pady=(8, 2)
        )
        self.tabla = ttk.Treeview(self.tabla_usuarios, columns=("usuario", "procesos", "horas", "jornadas"),
                                  show="headings", height=5)
        for clave, etiqueta, ancho in (
            ("usuario", "Usuario", 250), ("procesos", "Procesos ejecutados", 190),
            ("horas", "Horas ahorradas", 190), ("jornadas", "Jornadas ahorradas", 190),
        ):
            self.tabla.heading(clave, text=etiqueta)
            self.tabla.column(clave, width=ancho)
        self.tabla.pack(fill="x", padx=10, pady=(2, 10))
        graficos = ctk.CTkFrame(self.contenido, fg_color="transparent")
        graficos.pack(fill="x")
        self.grafico_usuarios = _figura(graficos, "Ahorro por usuario")
        self.grafico_modulos = _figura(graficos, "Ahorro por módulo")
        self.grafico_evolucion = _figura(graficos, "Evolución mensual y semanal", 2)
        self.grafico_usuarios[0].pack(side="left", fill="both", expand=True, padx=4)
        self.grafico_modulos[0].pack(side="left", fill="both", expand=True, padx=4)
        self.grafico_evolucion[0].pack(fill="x", padx=4, pady=5)
        self._config = {"CONTROL": 45, "NETTING": 20, "LIBERACION": 30}
        self._filas = []
        self._poblar_config()
        self.actualizar_datos()

    def _poblar_config(self):
        for modulo, entrada in self.entradas_tiempo.items():
            entrada.delete(0, "end")
            entrada.insert(0, str(self._config[modulo]))

    def guardar_tiempos(self):
        try:
            valores = {modulo: float(entrada.get().strip().replace(",", "."))
                       for modulo, entrada in self.entradas_tiempo.items()}
            if any(valor < 0 for valor in valores.values()):
                raise ValueError("Los tiempos manuales no pueden ser negativos.")
            guardar_config_ahorro(valores)
            self._config = valores
            self.actualizar_datos()
        except (ValueError, OSError) as exc:
            logger.exception("No se pudo guardar la configuración de ahorro")
            registrar_error_log(f"ERROR al guardar la configuración de ahorro: {exc}")
            messagebox.showerror("Indicador de ahorro", str(exc), parent=self)

    def _filtrar_periodo(self, filas):
        periodo = self.filtro_periodo.get()
        hoy = date.today()
        desde = {
            "Últimos 7 días": hoy - timedelta(days=6),
            "Últimos 30 días": hoy - timedelta(days=29),
            "Últimos 90 días": hoy - timedelta(days=89),
            "Año actual": hoy.replace(month=1, day=1),
            "Histórico completo": date.min,
        }[periodo]
        return [fila for fila in filas if (fecha := _evento(fila)) is not None and fecha.date() >= desde]

    def actualizar_datos(self):
        try:
            filas = cargar_ejecuciones()
        except (OSError, csv.Error) as exc:
            logger.exception("No se pudo actualizar el Indicador de Ahorro")
            registrar_error_log(f"ERROR al leer el Indicador de Ahorro: {exc}")
            messagebox.showerror("Indicador de ahorro", str(exc), parent=self)
            filas = []
        todas = calcular_ahorro(filas, self._config)
        seleccion = self._filtrar_periodo(filas)
        detalle = calcular_ahorro(seleccion, self._config)
        self._filas = detalle
        horas = sum(f["tiempo_ahorrado"] for f in detalle) / 60
        all_time = sum(f["tiempo_ahorrado"] for f in todas) / 60
        primer_fecha = min((_evento(f) for f in detalle if _evento(f)), default=None)
        dias_periodo = max(1, (date.today() - primer_fecha.date()).days + 1) if primer_fecha else 1
        semanas = max(1, dias_periodo / 7)
        meses = max(1, dias_periodo / 30.4375)
        semanales = defaultdict(float)
        mensuales = defaultdict(float)
        usuarios = defaultdict(lambda: [0, 0.0])
        modulos = defaultdict(float)
        for fila in detalle:
            fecha = _evento(fila)
            ahorro_horas = fila["tiempo_ahorrado"] / 60
            usuario = fila.get("usuario_windows") or "Sin usuario"
            usuarios[usuario][0] += 1
            usuarios[usuario][1] += ahorro_horas
            modulos[fila.get("modulo") or "Sin módulo"] += ahorro_horas
            if fecha:
                iso = fecha.isocalendar()
                semanales[f"{iso.year}-S{iso.week:02d}"] += ahorro_horas
                mensuales[fecha.strftime("%Y-%m")] += ahorro_horas
        self.marco_tarjetas.destroy()
        self.marco_tarjetas = _tarjetas(self.contenido, [
            ("Horas ahorradas", f"{_numero_legible(horas, 1)} h", ""),
            ("Jornadas ahorradas", _numero_legible(horas / 8, 1), "8 horas por jornada"),
            ("Procesos automatizados", len(detalle), ""),
            ("Promedio semanal", f"{_numero_legible(horas / semanas, 1)} h", ""),
            ("Promedio mensual", f"{_numero_legible(horas / meses, 1)} h", ""),
            ("Ahorro acumulado", f"{_numero_legible(all_time, 1)} h", "Histórico completo"),
        ], 3)
        self.marco_tarjetas.pack(fill="x", before=self.tabla_usuarios)
        self.tabla.delete(*self.tabla.get_children())
        for usuario, (cantidad, ahorro) in sorted(usuarios.items(), key=lambda item: item[1][1], reverse=True):
            self.tabla.insert("", "end", values=(usuario, cantidad, _numero_legible(ahorro, 1),
                                                   _numero_legible(ahorro / 8, 1)))
        self._pintar_barras(self.grafico_usuarios, usuarios, "h")
        self._pintar_barras(self.grafico_modulos, modulos, "h")
        self._pintar_evolucion(semanales, mensuales)

    def al_mostrar(self):
        try:
            self._config = cargar_config_ahorro()
            self._poblar_config()
        except (OSError, ValueError) as exc:
            logger.exception("No se pudo cargar la configuración del Indicador de Ahorro")
            registrar_error_log(f"ERROR en configuración de ahorro: {exc}")
            messagebox.showerror("Indicador de ahorro", str(exc), parent=self)
            self._config = {"CONTROL": 45, "NETTING": 20, "LIBERACION": 30}
            self._poblar_config()
        self.actualizar_datos()

    @staticmethod
    def _pintar_barras(grafico, resumen, unidad):
        _, figura, eje, lienzo = grafico
        eje.clear()
        _estilizar_eje(eje)
        valores = list(resumen.items()) if isinstance(resumen, dict) else list(resumen)
        if valores and isinstance(valores[0][1], list):
            valores = [(usuario, datos[1]) for usuario, datos in valores]
        valores.sort(key=lambda item: item[1], reverse=True)
        valores = valores[:10]
        if valores:
            eje.barh([v[0] for v in reversed(valores)], [v[1] for v in reversed(valores)], color=T.PRIMARIO)
            eje.set_xlabel(unidad, color=T.TEXTO_SECUNDARIO, fontsize=8)
        else:
            eje.text(0.5, 0.5, "Sin datos", ha="center", va="center")
        figura.tight_layout()
        lienzo.draw_idle()

    def _pintar_evolucion(self, semanales, mensuales):
        _, figura, ejes, lienzo = self.grafico_evolucion
        for eje, series, titulo in (
            (ejes[0], mensuales, "Ahorro mensual"), (ejes[1], semanales, "Ahorro semanal"),
        ):
            eje.clear()
            _estilizar_eje(eje)
            claves = sorted(series)[-12:]
            if claves:
                eje.plot(claves, [series[k] for k in claves], marker="o", color=T.PRIMARIO)
                eje.tick_params(axis="x", rotation=35)
                eje.set_title(titulo, fontsize=9, color=T.TEXTO_SECUNDARIO)
            else:
                eje.text(0.5, 0.5, "Sin datos", ha="center", va="center", transform=eje.transAxes)
        figura.tight_layout()
        lienzo.draw_idle()

    def exportar(self):
        destino = filedialog.asksaveasfilename(
            parent=self, title="Exportar KPI de ahorro", defaultextension=".xlsx",
            filetypes=[("Libro de Excel", "*.xlsx")], initialfile="kpi_ahorro_operacional.xlsx",
        )
        if not destino:
            return
        try:
            exportar_kpi(cargar_ejecuciones(), destino)
        except Exception as exc:
            logger.exception("No se pudo exportar el KPI")
            registrar_error_log(f"ERROR al exportar el KPI de ahorro: {type(exc).__name__}: {exc}")
            messagebox.showerror("Exportar KPI", str(exc), parent=self)
            return
        messagebox.showinfo("Exportar KPI", f"Archivo generado:\n{destino}", parent=self)
