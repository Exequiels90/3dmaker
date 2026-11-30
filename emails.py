"""Emails a clientes: aviso cuando avanza el estado de su pedido.

Usa la misma cuenta de Gmail (contraseña de aplicación) que el backup.
Se envía en segundo plano para no demorar el panel, y nunca rompe nada si falla.
"""
import html
import smtplib
import threading
from email.message import EmailMessage

STATUS_EMAIL_COPY = {
    'En cola': ('Tu pedido ya está en la fila de impresión',
                'confirmamos tu pedido y está anotado para imprimirse pronto.'),
    'Imprimiendo': ('¡Tu pedido se está imprimiendo!',
                    'en este momento tu pedido se está imprimiendo, capa por capa.'),
    'Listo para retirar': ('Tu pedido está listo 🎉',
                           'tu pedido está terminado. Escribinos para coordinar la entrega o el retiro.'),
    'Entregado': ('¡Gracias por tu compra!',
                  'tu pedido figura como entregado. ¡Esperamos que lo disfrutes!'),
}


def build_status_email(order, config, tracking_url, steps):
    """Arma el email (texto plano + HTML) para el cliente."""
    e = lambda v: html.escape(str(v if v is not None else ''))
    brand = config.company_name or 'Impresión 3D'
    title, body = STATUS_EMAIL_COPY[order.tracking_status]
    first = (order.customer_name or '').split(' ')[0]
    idx = steps.index(order.tracking_status) if order.tracking_status in steps else 0
    pct = int((idx + 1) / len(steps) * 100)
    items_html = ''.join(
        '<tr><td style="padding:7px 0;color:#12141f;font-size:14px">{q}× {n}{c}</td></tr>'.format(
            q=e(i.get('quantity')), n=e(i.get('name')),
            c=(' <span style="color:#8d91a3">· ' + e(i.get('color')) + '</span>') if i.get('color') else '')
        for i in order.items)

    msg = EmailMessage()
    msg['Subject'] = f"{title} · Pedido #{order.id}"
    msg['From'] = f"{brand} <{config.backup_smtp_user}>"
    msg['To'] = order.customer_email
    msg.set_content(
        f"Hola {first}, {body}\n\n"
        f"Estado: {order.tracking_status} (paso {idx + 1} de {len(steps)})\n"
        f"Seguí tu pedido acá: {tracking_url}\n\n{brand}")

    html_body = f"""<!doctype html><html><body style="margin:0;background:#f5f5f8;font-family:Inter,'Segoe UI',Arial,sans-serif">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f5f5f8;padding:32px 12px"><tr><td align="center">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:520px;background:#ffffff;border-radius:18px;overflow:hidden;border:1px solid #e6e7ee">
<tr><td style="background:#0b0d18;padding:22px 28px;color:#ffffff;font-size:18px;font-weight:700">{e(brand)}</td></tr>
<tr><td style="padding:28px">
<p style="margin:0 0 6px;font-size:12px;color:#8d91a3;text-transform:uppercase;letter-spacing:.08em;font-weight:700">Pedido #{order.id}</p>
<h1 style="margin:0 0 12px;font-size:24px;line-height:1.25;color:#0b0d18">{e(title)}</h1>
<p style="margin:0 0 22px;font-size:15px;line-height:1.6;color:#5e6378">Hola {e(first)}, {e(body)}</p>
<div style="background:#e6e7ee;border-radius:6px;height:8px;overflow:hidden"><div style="width:{pct}%;height:8px;background:#4d5ef0;background-image:linear-gradient(115deg,#22c3d3,#4d6bf0,#b95ae6)"></div></div>
<p style="margin:8px 0 22px;font-size:13px;color:#8d91a3">Paso {idx + 1} de {len(steps)}: <strong style="color:#0b0d18">{e(order.tracking_status)}</strong></p>
<table role="presentation" width="100%" style="border-top:1px solid #e6e7ee;border-bottom:1px solid #e6e7ee;margin-bottom:24px">{items_html}</table>
<a href="{e(tracking_url)}" style="display:inline-block;background:#0b0d18;color:#ffffff;text-decoration:none;font-weight:600;font-size:15px;padding:14px 26px;border-radius:999px">Ver estado del pedido</a>
</td></tr>
<tr><td style="padding:18px 28px;background:#fafafc;color:#8d91a3;font-size:12px;line-height:1.5">Recibís este email porque hiciste un pedido en {e(brand)}.<br>Código de seguimiento: <strong>{e(order.tracking_code)}</strong></td></tr>
</table></td></tr></table></body></html>"""
    msg.add_alternative(html_body, subtype='html')
    return msg


def notify_customer_status(app, order_id, tracking_url, steps):
    """Envía el aviso en un hilo aparte (el panel responde al instante)."""
    def _send():
        from models import db, GlobalConfig, CustomerOrder
        with app.app_context():
            try:
                config = GlobalConfig.get_singleton()
                order = db.session.get(CustomerOrder, order_id)
                if not (order and config and config.customer_email_enabled and order.customer_email
                        and order.tracking_status in STATUS_EMAIL_COPY
                        and config.backup_smtp_user and config.backup_smtp_password):
                    return
                msg = build_status_email(order, config, tracking_url, steps)
                with smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=20) as smtp:
                    smtp.login(config.backup_smtp_user, config.backup_smtp_password)
                    smtp.send_message(msg)
                print(f"✉️ Aviso enviado a {order.customer_email} (pedido #{order_id}: {order.tracking_status})")
            except Exception as ex:
                print(f"⚠️ No se pudo enviar el email al cliente (pedido #{order_id}): {ex}")

    threading.Thread(target=_send, daemon=True).start()
