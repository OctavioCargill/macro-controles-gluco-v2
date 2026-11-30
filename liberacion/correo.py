"""Abre un mail nuevo, listo para enviar, con el adjunto del 067 final.

1. Outlook de escritorio (clásico) por COM (pywin32): el mail se abre con Para, CC, asunto, cuerpo, la firma
   del usuario y el adjunto. No se envía solo: el usuario lo revisa y aprieta «Enviar».
2. Si no hay Outlook clásico (o pywin32), se arma un borrador .eml (X-Unsent: 1) y se abre con el programa de
   correo predeterminado de Windows, que lo muestra como mail nuevo para enviar.

Todo es local: la app no se conecta a ningún servidor de correo.
"""

import logging
import mimetypes
import os
import re
import sys
from email.message import EmailMessage
from email.utils import formatdate
from pathlib import Path

logger = logging.getLogger(__name__)

SEPARADORES = re.compile(r"[;,\n]+")


class CorreoNoDisponible(RuntimeError):
    pass


def separar_direcciones(texto):
    """«a@x.com; b@x.com, c@x.com» → ['a@x.com', 'b@x.com', 'c@x.com'] (sin repetidos, en orden)."""
    if isinstance(texto, (list, tuple)):
        texto = ";".join(str(t) for t in texto)
    vistos, direcciones = set(), []
    for parte in SEPARADORES.split(str(texto or "")):
        parte = parte.strip()
        if parte and parte.casefold() not in vistos:
            vistos.add(parte.casefold())
            direcciones.append(parte)
    return direcciones


def direccion_valida(direccion):
    return bool(re.fullmatch(r"[^@\s;,<>]+@[^@\s;,<>]+\.[^@\s;,<>]+", direccion.strip()))


def _abrir_con_outlook(para, cc, asunto, html, adjunto):
    try:
        import pythoncom  # noqa: F401  (viene con pywin32)
        import win32com.client
    except ImportError as exc:
        raise CorreoNoDisponible("pywin32 no está instalado") from exc
    try:
        pythoncom.CoInitialize()
    except Exception:  # pragma: no cover
        pass
    try:
        outlook = win32com.client.Dispatch("Outlook.Application")
        mail = outlook.CreateItem(0)                       # 0 = olMailItem
    except Exception as exc:
        raise CorreoNoDisponible(f"Outlook no respondió: {exc}") from exc
    mail.To = "; ".join(para)
    mail.CC = "; ".join(cc)
    mail.Subject = asunto
    if adjunto:
        mail.Attachments.Add(str(Path(adjunto).resolve()))
    mail.Display()                                         # al mostrarlo, Outlook agrega la firma del usuario
    try:
        firma = mail.HTMLBody or ""
    except Exception:  # pragma: no cover
        firma = ""
    if "<body" in firma.lower():
        inicio = firma.lower().index("<body")
        cierre = firma.index(">", inicio) + 1
        mail.HTMLBody = firma[:cierre] + html + firma[cierre:]
    else:
        mail.HTMLBody = html + firma
    return "outlook"


def armar_eml(para, cc, asunto, texto, html, adjunto, carpeta):
    mensaje = EmailMessage()
    mensaje["To"] = ", ".join(para)
    if cc:
        mensaje["Cc"] = ", ".join(cc)
    mensaje["Subject"] = asunto
    mensaje["Date"] = formatdate(localtime=True)
    mensaje["X-Unsent"] = "1"                              # Outlook lo abre como borrador para enviar
    mensaje.set_content(texto)
    mensaje.add_alternative(f"<html><body>{html}</body></html>", subtype="html")
    if adjunto:
        adjunto = Path(adjunto)
        tipo, _ = mimetypes.guess_type(adjunto.name)
        principal, secundario = (tipo or "application/octet-stream").split("/", 1)
        mensaje.add_attachment(adjunto.read_bytes(), maintype=principal, subtype=secundario, filename=adjunto.name)
    carpeta = Path(carpeta)
    carpeta.mkdir(parents=True, exist_ok=True)
    nombre = re.sub(r'[\\/:*?"<>|]+', "-", asunto).strip() or "mail"
    ruta = carpeta / f"{nombre}.eml"
    ruta.write_bytes(bytes(mensaje))
    return ruta


def abrir_mail(para, cc, asunto, texto, html, adjunto, carpeta_borrador):
    """Abre el mail para enviar. Devuelve «outlook» o la ruta del .eml que se abrió."""
    para, cc = separar_direcciones(para), separar_direcciones(cc)
    if sys.platform == "win32":
        try:
            return _abrir_con_outlook(para, cc, asunto, html, adjunto)
        except CorreoNoDisponible as exc:
            logger.info("Outlook por COM no disponible (%s); se abre un borrador .eml.", exc)
        except Exception:
            logger.exception("Falló Outlook por COM; se abre un borrador .eml.")
    ruta = armar_eml(para, cc, asunto, texto, html, adjunto, carpeta_borrador)
    if sys.platform == "win32":
        os.startfile(str(ruta))  # noqa: S606 - abre el borrador con el programa de correo predeterminado
    return ruta
