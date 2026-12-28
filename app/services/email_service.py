from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
import html
import logging
import re
import smtplib
import ssl
from typing import Optional

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)


@dataclass
class EmailDeliveryResult:
    sent: bool
    provider: str
    note: Optional[str] = None


def _deliver_smtp_message(msg: EmailMessage) -> None:
    """Envía un EmailMessage usando SMTP estándar / Gmail (STARTTLS en 587 o SSL en 465)."""
    host = settings.SMTP_HOST.strip()
    port = settings.SMTP_PORT
    user = (settings.SMTP_USER or "").strip()
    raw_pwd = (settings.SMTP_PASSWORD or "").strip()
    # En Gmail las contraseñas de aplicación suelen copiarse con espacios ("abcd efgh ijkl mnop")
    password = re.sub(r"\s+", "", raw_pwd) if "gmail.com" in host.lower() else raw_pwd

    context = ssl.create_default_context()
    if settings.SMTP_SSL or port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=settings.SMTP_TIMEOUT_SECONDS, context=context) as server:
            server.login(user, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=settings.SMTP_TIMEOUT_SECONDS) as server:
            server.ehlo()
            if settings.SMTP_STARTTLS:
                server.starttls(context=context)
                server.ehlo()
            server.login(user, password)
            server.send_message(msg)


def _deliver_resend_message(
    *,
    sender_header: str,
    to_email: str,
    subject: str,
    plain_body: str,
    html_body: str,
) -> None:
    """Envía un correo usando la API HTTPS de Resend (puerto 443)."""
    api_key = (settings.RESEND_API_KEY or "").strip()
    response = httpx.post(
        "https://api.resend.com/emails",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "from": sender_header,
            "to": [to_email],
            "subject": subject,
            "html": html_body,
            "text": plain_body,
        },
        timeout=settings.SMTP_TIMEOUT_SECONDS,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"Resend API {response.status_code}: {response.text[:300]}")


def _send_email_message(
    *,
    to_email: str,
    subject: str,
    plain_body: str,
    html_body: str,
    unconfigured_note: str,
    failure_note: str,
    dev_preview_log: str,
) -> EmailDeliveryResult:
    """Prioriza Resend (HTTPS 443) si está configurado y mantiene SMTP como fallback local."""
    clean_to = to_email.strip().lower()
    sender_email = (
        settings.SMTP_FROM_EMAIL or settings.SMTP_USER or "noreply@sellfolder.com"
    ).strip()
    sender_name = settings.SMTP_FROM_NAME.strip() or "SellFolder"
    sender_header = formataddr((sender_name, sender_email))

    if settings.resend_configured:
        try:
            _deliver_resend_message(
                sender_header=sender_header,
                to_email=clean_to,
                subject=subject,
                plain_body=plain_body,
                html_body=html_body,
            )
            return EmailDeliveryResult(sent=True, provider="resend", note=None)
        except Exception as exc:
            logger.error("Error enviando correo vía Resend a %s: %s", clean_to, exc)
            return EmailDeliveryResult(sent=False, provider="resend", note=failure_note)

    if not settings.smtp_configured:
        if settings.ENVIRONMENT == "development":
            logger.warning(dev_preview_log)
        return EmailDeliveryResult(
            sent=False,
            provider="unconfigured",
            note=unconfigured_note,
        )

    sender_domain = sender_email.split("@", 1)[1] if "@" in sender_email else "sellfolder.com"
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender_header
    msg["To"] = clean_to
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=sender_domain)
    msg.set_content(plain_body)
    msg.add_alternative(html_body, subtype="html")

    try:
        _deliver_smtp_message(msg)
        return EmailDeliveryResult(sent=True, provider="smtp", note=None)
    except Exception as exc:
        logger.error("Error enviando correo SMTP a %s: %s", clean_to, exc)
        return EmailDeliveryResult(sent=False, provider="smtp", note=failure_note)


def send_guest_invitation_email(
    *,
    to_email: str,
    guest_name: Optional[str],
    inviter_name: str,
    workspace_name: str,
    action_url: str,
    already_has_account: bool = False,
) -> EmailDeliveryResult:
    """
    Construye y envía el correo de invitación para que el invitado asigne su contraseña
    y entre directamente al espacio de trabajo en SellFolder.
    """
    clean_guest = (guest_name or "").strip()
    greeting_plain = f"Hola {clean_guest}," if clean_guest else "Hola,"
    greeting_html = f"Hola <strong>{html.escape(clean_guest)}</strong>," if clean_guest else "Hola,"

    safe_inviter = html.escape(inviter_name.strip() or "Un propietario")
    safe_workspace = html.escape(workspace_name.strip() or "SellFolder")
    safe_url = html.escape(action_url, quote=True)

    if already_has_account:
        subject = f'Te han invitado al espacio "{workspace_name}" en SellFolder'
        cta_label = "Entrar al espacio como invitado"
        intro_plain = (
            f'{inviter_name} te ha agregado como invitado al espacio de trabajo "{workspace_name}" en SellFolder.\n\n'
            f"Como ya tienes una cuenta asociada a este correo, puedes acceder directamente pulsando aquí:\n"
            f"{action_url}\n"
        )
        intro_html = (
            f"{safe_inviter} te ha agregado como <strong>invitado</strong> al espacio de trabajo "
            f"<strong>{safe_workspace}</strong> en SellFolder.<br><br>"
            "Como ya tienes una cuenta con este correo, entra directamente con tu contraseña actual."
        )
    else:
        subject = f'Invitación a "{workspace_name}" en SellFolder — Asigna tu contraseña'
        cta_label = "Asignar mi contraseña y entrar"
        intro_plain = (
            f'{inviter_name} te ha invitado a colaborar en el espacio de trabajo "{workspace_name}" en SellFolder.\n\n'
            f"Haz clic en el siguiente botón para asignar tu contraseña personal y entrar directamente como invitado:\n"
            f"{action_url}\n"
        )
        intro_html = (
            f"{safe_inviter} te ha invitado a colaborar como <strong>invitado</strong> en el espacio de trabajo "
            f"<strong>{safe_workspace}</strong> en SellFolder.<br><br>"
            "Haz clic en el botón de abajo para asignar tu contraseña y entrar directamente a la plataforma:"
        )

    plain_body = (
        f"{greeting_plain}\n\n"
        f"{intro_plain}\n"
        "Si no esperabas esta invitación, puedes ignorar este mensaje.\n"
    )

    html_body = f"""<!DOCTYPE html>
<html lang="es">
  <body style="margin:0;padding:0;background-color:#f8fafc;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#0f172a;">
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="padding:32px 16px;">
      <tr>
        <td align="center">
          <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:520px;background:#ffffff;border:1px solid #e2e8f0;border-radius:16px;padding:32px 28px;">
            <tr>
              <td style="padding-bottom:20px;">
                <div style="display:inline-block;width:38px;height:38px;line-height:38px;text-align:center;border-radius:10px;background:#0f172a;color:#ffffff;font-weight:800;font-size:14px;">SF</div>
              </td>
            </tr>
            <tr>
              <td style="font-size:20px;font-weight:700;color:#0f172a;padding-bottom:12px;">
                Invitación a {safe_workspace}
              </td>
            </tr>
            <tr>
              <td style="font-size:15px;line-height:1.6;color:#334155;padding-bottom:24px;">
                {greeting_html}<br><br>
                {intro_html}
              </td>
            </tr>
            <tr>
              <td style="padding-bottom:26px;">
                <a href="{safe_url}" style="display:inline-block;background:#0f172a;color:#ffffff;text-decoration:none;font-weight:600;font-size:15px;padding:13px 22px;border-radius:10px;">
                  {html.escape(cta_label)}
                </a>
              </td>
            </tr>
            <tr>
              <td style="font-size:12px;line-height:1.5;color:#64748b;border-top:1px solid #f1f5f9;padding-top:16px;">
                Si el botón no se abre en tu gestor de correo, copia y pega esta dirección en tu navegador:<br>
                <a href="{safe_url}" style="color:#0d9488;word-break:break-all;">{safe_url}</a>
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>"""

    return _send_email_message(
        to_email=to_email,
        subject=subject,
        plain_body=plain_body,
        html_body=html_body,
        unconfigured_note=(
            "Invitación guardada. Añade RESEND_API_KEY o la contraseña de correo "
            "en SMTP_PASSWORD dentro de back/.env para que los correos salgan automáticamente."
        ),
        failure_note=(
            "La invitación quedó registrada, pero falló el envío de correo. "
            "Verifica RESEND_API_KEY o la configuración SMTP y pulsa 'Reenviar correo'."
        ),
        dev_preview_log=(
            f"Falta RESEND_API_KEY/SMTP_PASSWORD en .env. Vista previa local de correo para "
            f"<{to_email}> -> {action_url}"
        ),
    )


def send_registration_verification_email(
    *,
    to_email: str,
    first_name: str,
    code: str,
    expires_minutes: int = 10,
) -> EmailDeliveryResult:
    """Envía el código numérico de 6 dígitos para verificar el correo durante el registro."""
    clean_name = first_name.strip()
    greeting_plain = f"Hola {clean_name}," if clean_name else "Hola,"
    greeting_html = f"Hola <strong>{html.escape(clean_name)}</strong>," if clean_name else "Hola,"
    safe_code = html.escape(code.strip())

    subject = f"{code} es tu código de verificación de SellFolder"
    plain_body = (
        f"{greeting_plain}\n\n"
        f"Tu código de verificación para crear tu cuenta en SellFolder es:\n\n"
        f"    {code}\n\n"
        f"Este código caduca en {expires_minutes} minutos.\n\n"
        "Si no solicitaste este código, puedes ignorar este correo.\n"
    )

    html_body = f"""<!DOCTYPE html>
<html lang="es">
  <body style="margin:0;padding:0;background-color:#f8fafc;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#0f172a;">
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="padding:32px 16px;">
      <tr>
        <td align="center">
          <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:480px;background:#ffffff;border:1px solid #e2e8f0;border-radius:16px;padding:32px 28px;">
            <tr>
              <td style="padding-bottom:18px;">
                <div style="display:inline-block;width:38px;height:38px;line-height:38px;text-align:center;border-radius:10px;background:#0f172a;color:#ffffff;font-weight:800;font-size:14px;">SF</div>
              </td>
            </tr>
            <tr>
              <td style="font-size:20px;font-weight:700;color:#0f172a;padding-bottom:10px;">
                Verifica tu correo electrónico
              </td>
            </tr>
            <tr>
              <td style="font-size:15px;line-height:1.6;color:#334155;padding-bottom:20px;">
                {greeting_html}<br><br>
                Introduce este código de 6 dígitos en SellFolder para continuar con el registro:
              </td>
            </tr>
            <tr>
              <td align="center" style="padding-bottom:22px;">
                <div style="display:inline-block;letter-spacing:8px;font-size:28px;font-weight:800;color:#0f172a;background:#f1f5f9;border:1px solid #cbd5e1;border-radius:12px;padding:14px 26px;">
                  {safe_code}
                </div>
              </td>
            </tr>
            <tr>
              <td style="font-size:13px;line-height:1.5;color:#64748b;border-top:1px solid #f1f5f9;padding-top:16px;">
                ⏱ Este código caduca en <strong>{expires_minutes} minutos</strong>. Si no solicitaste este registro, puedes ignorar este mensaje.
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>"""

    return _send_email_message(
        to_email=to_email,
        subject=subject,
        plain_body=plain_body,
        html_body=html_body,
        unconfigured_note="Correo no configurado.",
        failure_note="No se pudo enviar el correo de verificación.",
        dev_preview_log=(
            f"Falta RESEND_API_KEY/SMTP_PASSWORD en .env. Código de verificación local para "
            f"<{to_email}>: {code}"
        ),
    )
