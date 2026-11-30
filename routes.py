from flask import Blueprint, render_template, request, jsonify, current_app, flash, redirect, url_for, Response, session, send_from_directory
from flask_login import login_user, logout_user, login_required, current_user
from werkzeug.utils import secure_filename
from models import (db, Product, Material, Printer, GlobalConfig, Order, OrderItem,
                    Customer, WasteLog, MaintenanceLog, Supplier, ProductMaterial, Expense, User, CustomerOrder, ProductImage, Category, QuoteRequest)
from extensions import limiter
from images import save_product_image, thumb_path_for
from emails import notify_customer_status, STATUS_EMAIL_COPY
from datetime import datetime, timedelta
from sqlalchemy import func, extract
import json
import requests
import os
import uuid

main = Blueprint('main', __name__)


def admin_required(view):
    """Restringe una vista a usuarios con rol 'admin' (usar debajo de @login_required)."""
    from functools import wraps

    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user.is_authenticated or current_user.role != 'admin':
            if request.path.startswith('/api/'):
                return jsonify({'error': 'Solo un administrador puede hacer esto'}), 403
            flash('Esa sección es solo para administradores.', 'warning')
            return redirect(url_for('main.dashboard'))
        return view(*args, **kwargs)
    return wrapped

QUOTE_UPLOAD_SUBDIR = os.path.join('instance', 'uploads', 'quotes')
ALLOWED_QUOTE_EXTENSIONS = {'.stl', '.obj', '.3mf', '.step', '.stp', '.jpg', '.jpeg', '.png', '.pdf'}
MAX_QUOTE_FILE_SIZE = 20 * 1024 * 1024  # 20 MB


def _quote_upload_dir():
    """Directorio absoluto donde se guardan los archivos de cotización (se crea si no existe)."""
    basedir = os.path.abspath(os.path.dirname(__file__))
    path = os.path.join(basedir, QUOTE_UPLOAD_SUBDIR)
    os.makedirs(path, exist_ok=True)
    return path


# ==================== IMÁGENES DE PRODUCTO (subida rápida desde el panel) ====================
# Guardadas en static/ para poder servirlas directo con <img src="...">.
# Pensadas como almacenamiento "de paso": el admin las sube rápido desde el celular
# y más adelante las reemplaza por un link externo (Drive/OneDrive) para liberar espacio.
PRODUCT_IMAGE_UPLOAD_SUBDIR = os.path.join('static', 'uploads', 'products')
PRODUCT_IMAGE_URL_MARKER = '/static/uploads/products/'
ALLOWED_PRODUCT_IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.gif', '.webp'}
MAX_PRODUCT_IMAGE_SIZE = 20 * 1024 * 1024  # 20 MB (los GIF pesan)


def _product_image_upload_dir():
    """Directorio absoluto donde se guardan las imágenes/GIF subidos de productos (se crea si no existe)."""
    basedir = os.path.abspath(os.path.dirname(__file__))
    path = os.path.join(basedir, PRODUCT_IMAGE_UPLOAD_SUBDIR)
    os.makedirs(path, exist_ok=True)
    return path


def _is_local_product_image(url):
    """True si la URL apunta a un archivo subido localmente (no un link externo tipo Drive/OneDrive)."""
    return bool(url) and PRODUCT_IMAGE_URL_MARKER in url


def _delete_local_product_image(url):
    """Borra del disco un archivo de imagen de producto subido localmente, si ya no lo usa ningún producto."""
    if not _is_local_product_image(url):
        return
    # No borrar si algún producto (imagen principal o galería) todavía referencia esta misma URL
    still_used = (Product.query.filter_by(image_url=url).first()
                  or ProductImage.query.filter_by(image_url=url).first())
    if still_used:
        return
    filename = os.path.basename(url.split(PRODUCT_IMAGE_URL_MARKER)[-1].split('?')[0])
    if not filename:
        return
    full_path = os.path.join(_product_image_upload_dir(), filename)
    try:
        if os.path.isfile(full_path):
            os.remove(full_path)
        thumb = thumb_path_for(_product_image_upload_dir(), filename)
        if os.path.isfile(thumb):
            os.remove(thumb)
    except OSError:
        pass


def _thumb_url(url):
    """Versión liviana de una imagen para las tarjetas del catálogo.
    - Subida al servidor: la miniatura de static/uploads/products/thumbs/ (si existe).
    - Google Drive (lh3.googleusercontent.com): Google la entrega achicada con el sufijo =w720.
    - Cualquier otro link: la misma imagen."""
    if not url:
        return url
    if _is_local_product_image(url):
        filename = os.path.basename(url.split(PRODUCT_IMAGE_URL_MARKER)[-1].split('?')[0])
        if os.path.isfile(thumb_path_for(_product_image_upload_dir(), filename)):
            return PRODUCT_IMAGE_URL_MARKER + 'thumbs/' + os.path.splitext(filename)[0] + '.jpg'
        return url
    if 'lh3.googleusercontent.com/d/' in url and '=' not in url.rsplit('/', 1)[-1]:
        return url + '=w720'
    return url


# ==================== TELEGRAM NOTIFICATIONS ====================

TELEGRAM_RETRIES = 4


def _mask_token(text):
    """Saca el token del bot de los mensajes de error antes de escribirlos en el log."""
    import re
    return re.sub(r'bot\d+:[\w-]+', 'bot***', str(text))


def _telegram_request(method, config, data=None, json_payload=None, file_path=None, timeout=10):
    """Llama a la API de Telegram reintentando ante fallas de red.

    En PythonAnywhere (cuenta gratis) todo sale por un proxy que a veces
    responde "503 Tunnel connection failed" de forma intermitente: un solo
    intento hace que el aviso llegue "a veces sí, a veces no". Por eso se
    reintenta varias veces con una pausa corta antes de darlo por perdido.
    Devuelve (ok, motivo)."""
    import time
    url = f"https://api.telegram.org/bot{config.telegram_bot_token}/{method}"
    last_error = ''
    for attempt in range(1, TELEGRAM_RETRIES + 1):
        try:
            if file_path:
                with open(file_path, 'rb') as f:
                    response = requests.post(url, data=data, files={"document": f}, timeout=(5, timeout))
            else:
                response = requests.post(url, json=json_payload, timeout=(5, timeout))
            if response.status_code == 200:
                return True, ''
            last_error = f"HTTP {response.status_code}: {response.text[:300]}"
            # 4xx (token/chat_id mal cargados, HTML inválido) no se arregla reintentando
            if 400 <= response.status_code < 500 and response.status_code != 429:
                break
        except requests.RequestException as e:
            last_error = _mask_token(e)
        if attempt < TELEGRAM_RETRIES:
            time.sleep(0.7 * attempt)
    print(f"⚠️ Telegram ({method}) falló tras {attempt} intento(s): {_mask_token(last_error)[:400]}")
    return False, last_error


def _telegram_queue_path():
    from flask import current_app
    return os.path.join(current_app.instance_path, 'telegram_pendientes.json')


def _telegram_queue(item):
    """Guarda un aviso que no se pudo mandar para reintentarlo más tarde."""
    try:
        path = _telegram_queue_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        pending = []
        if os.path.exists(path):
            with open(path, encoding='utf-8') as f:
                pending = json.load(f)
        pending.append(dict(item, queued_at=datetime.utcnow().isoformat()))
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(pending[-50:], f, ensure_ascii=False)
    except Exception as e:
        print(f"⚠️ No se pudo guardar el aviso pendiente de Telegram: {e}")


_last_telegram_flush = {'t': 0.0}


def flush_telegram_queue(min_interval=60):
    """Reintenta los avisos pendientes (como mucho una vez por minuto).
    Se llama al final de las visitas a la web, así un aviso que falló por el
    proxy llega igual unos minutos después."""
    import time
    now = time.time()
    if now - _last_telegram_flush['t'] < min_interval:
        return
    _last_telegram_flush['t'] = now
    try:
        path = _telegram_queue_path()
        if not os.path.exists(path):
            return
        with open(path, encoding='utf-8') as f:
            pending = json.load(f)
        if not pending:
            return
        config = GlobalConfig.get_singleton()
        if not config or not config.telegram_bot_token or not config.telegram_chat_id:
            return
        remaining = []
        for item in pending:
            # descartar avisos de más de 3 días
            try:
                if datetime.utcnow() - datetime.fromisoformat(item.get('queued_at')) > timedelta(days=3):
                    continue
            except Exception:
                pass
            if remaining:  # si ya falló uno, no insistir con el resto en esta pasada
                remaining.append(item)
                continue
            text = item.get('text', '')
            if item.get('file_path') and os.path.exists(item['file_path']):
                ok, _ = _telegram_request('sendDocument', config, data={'chat_id': config.telegram_chat_id, 'caption': text[:1024], 'parse_mode': 'HTML'}, file_path=item['file_path'], timeout=20)
            else:
                ok, _ = _telegram_request('sendMessage', config, json_payload={'chat_id': config.telegram_chat_id, 'text': '🔁 <i>(aviso demorado)</i>\n' + text, 'parse_mode': 'HTML', 'disable_web_page_preview': True})
            if not ok:
                remaining.append(item)
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(remaining, f, ensure_ascii=False)
    except Exception as e:
        print(f"⚠️ Error reintentando avisos de Telegram: {e}")


def send_telegram_message(text, config=None, force=False, queue_on_fail=True):
    """Envía un mensaje de texto por Telegram usando el bot configurado.
    No lanza excepciones: si falla no rompe el flujo del pedido; reintenta
    varias veces y, si igual no sale, lo deja en cola para mandarlo después.
    `force=True` ignora el interruptor de notificaciones activas (botón de prueba)."""
    try:
        config = config or GlobalConfig.get_singleton()
        if not config:
            return False
        if not force and not config.telegram_notify_enabled:
            return False
        if not config.telegram_bot_token or not config.telegram_chat_id:
            return False
        payload = {
            'chat_id': config.telegram_chat_id,
            'text': text,
            'parse_mode': 'HTML',
            'disable_web_page_preview': True
        }
        ok, error = _telegram_request('sendMessage', config, json_payload=payload)
        if not ok and queue_on_fail and not error.startswith('HTTP 4'):
            _telegram_queue({'text': text})
        return ok
    except Exception as e:
        print(f"⚠️ No se pudo enviar la notificación de Telegram: {_mask_token(e)}")
        return False


def _clean_dimensions(value):
    """Medidas tal como las escribe el dueño (ej: "12 x 8 x 5 cm"), prolijas y acotadas."""
    import re as _re
    text = _re.sub(r'\s+', ' ', str(value or '')).strip()[:120]
    # "12x8x5" o "12 x 8 x 5" → "12 × 8 × 5" (sólo entre números)
    text = _re.sub(r'(?<=\d)\s*[xX×*]\s*(?=\d)', ' × ', text)
    return text or None


def _h(value):
    """Escapa texto ingresado por clientes antes de mandarlo a Telegram (parse_mode HTML)."""
    import html
    return html.escape(str(value or ''), quote=False)


def notify_new_customer_order(customer_order):
    """Arma y envía el mensaje de aviso de un pedido nuevo desde el catálogo."""
    try:
        items = customer_order.items if hasattr(customer_order, 'items') else json.loads(customer_order.items_json)
        lines = []
        for item in items:
            name = _h(item.get('name', 'Producto'))
            if item.get('color'):
                name += f" ({_h(item['color'])})"
            qty = item.get('quantity', 1)
            unit_price = item.get('unit_price', 0)
            lines.append(f"• {name} x{qty} — ${unit_price:.2f}" if isinstance(unit_price, (int, float)) else f"• {name} x{qty}")
        items_text = "\n".join(lines) if lines else "(sin detalle)"

        text = (
            f"🛎️ <b>¡Nuevo pedido en el catálogo!</b>\n\n"
            f"👤 <b>Cliente:</b> {_h(customer_order.customer_name)}\n"
            f"📞 <b>Teléfono:</b> {_h(customer_order.customer_phone)}\n"
        )
        if customer_order.customer_email:
            text += f"✉️ <b>Email:</b> {_h(customer_order.customer_email)}\n"
        if getattr(customer_order, 'notes', None):
            text += f"📝 <b>Comentarios:</b> {_h(customer_order.notes)}\n"
        text += (
            f"\n🧾 <b>Pedido #{customer_order.id}</b>\n{items_text}\n\n"
            f"💰 <b>Total:</b> ${customer_order.total_amount:.2f}\n"
            f"⏳ Vence en 48hs si no se confirma."
        )
        send_telegram_message(text)
    except Exception as e:
        print(f"⚠️ No se pudo armar la notificación de Telegram del pedido: {e}")


def send_telegram_document(file_path, caption='', config=None, force=False):
    """Envía un archivo (ej: STL de una cotización) directo al Telegram del dueño.
    Igual que send_telegram_message: reintenta, encola si falla y nunca lanza excepciones."""
    try:
        config = config or GlobalConfig.get_singleton()
        if not config:
            return False
        if not force and not config.telegram_notify_enabled:
            return False
        if not config.telegram_bot_token or not config.telegram_chat_id:
            return False
        if not os.path.exists(file_path):
            return False
        data = {'chat_id': config.telegram_chat_id, 'caption': caption[:1024], 'parse_mode': 'HTML'}
        ok, error = _telegram_request('sendDocument', config, data=data, file_path=file_path, timeout=20)
        if not ok and not error.startswith('HTTP 4'):
            _telegram_queue({'text': caption, 'file_path': file_path})
            return None  # encolado: que el llamador no mande además el texto suelto
        return ok
    except Exception as e:
        print(f"⚠️ No se pudo enviar el archivo por Telegram: {_mask_token(e)}")
        return False


def notify_new_quote_request(quote):
    """Arma y envía el aviso de una solicitud de cotización nueva."""
    try:
        text = (
            f"🧩 <b>¡Nueva solicitud de cotización!</b>\n\n"
            f"👤 <b>Cliente:</b> {_h(quote.customer_name)}\n"
            f"📞 <b>Teléfono:</b> {_h(quote.customer_phone)}\n"
        )
        if quote.customer_email:
            text += f"✉️ <b>Email:</b> {_h(quote.customer_email)}\n"
        text += f"\n📝 <b>Descripción:</b>\n{_h(quote.description)}\n\n📦 <b>Cantidad:</b> {quote.quantity}\n"
        if quote.reference_link:
            text += f"🔗 <b>Referencia:</b> {_h(quote.reference_link)}\n"
        text += f"\n🔖 Cotización #{quote.id}"

        if quote.file_path:
            full_path = os.path.join(_quote_upload_dir(), quote.file_path)
            if len(text) <= 1000:
                # None = quedó en cola con el archivo; no duplicar con el texto suelto
                if send_telegram_document(full_path, caption=text) is not False:
                    return
            else:
                # Telegram corta los epígrafes en 1024 caracteres (y un corte a mitad
                # de una etiqueta HTML hace que rechace el mensaje): texto aparte.
                send_telegram_message(text)
                send_telegram_document(full_path, caption=f"📎 Archivo de la cotización #{quote.id}")
                return
        send_telegram_message(text)
    except Exception as e:
        print(f"⚠️ No se pudo armar la notificación de Telegram de la cotización: {e}")


def _generate_tracking_code():
    """Genera un código corto único (no adivinable) para el link público de seguimiento."""
    code = uuid.uuid4().hex[:10].upper()
    while CustomerOrder.query.filter_by(tracking_code=code).first() is not None:
        code = uuid.uuid4().hex[:10].upper()
    return code


TRACKING_STEPS = ['Recibido', 'En cola', 'Imprimiendo', 'Listo para retirar', 'Entregado']


def send_backup_email(config=None, force=False):
    """Envía la base de datos (so.sqlite) por email como respaldo.
    Pensado para ejecutarse desde un Scheduled Task de PythonAnywhere (backup.py)
    o manualmente desde el botón de prueba en Configuración. Usa Gmail SMTP con
    una contraseña de aplicación. No lanza excepciones: siempre devuelve (ok, mensaje)."""
    import smtplib
    from email.message import EmailMessage
    try:
        config = config or GlobalConfig.get_singleton()
        if not config:
            return False, 'No hay configuración cargada'
        if not force and not config.backup_enabled:
            return False, 'El backup automático está desactivado'
        if not config.backup_email_to or not config.backup_smtp_user or not config.backup_smtp_password:
            return False, 'Faltan completar los datos de email para el backup (destino, cuenta y contraseña de aplicación)'

        db_uri = current_app.config.get('SQLALCHEMY_DATABASE_URI', '')
        db_path = db_uri.replace('sqlite:///', '', 1)
        if not db_path or not os.path.exists(db_path):
            return False, 'No se encontró el archivo de la base de datos'

        msg = EmailMessage()
        msg['Subject'] = f"Backup {config.company_name or 'Taller 3D'} - {datetime.utcnow().strftime('%Y-%m-%d')}"
        msg['From'] = config.backup_smtp_user
        msg['To'] = config.backup_email_to
        msg.set_content('Backup automático de la base de datos adjunto. Guardalo en un lugar seguro.')

        with open(db_path, 'rb') as f:
            msg.add_attachment(
                f.read(), maintype='application', subtype='octet-stream',
                filename=f"backup_{datetime.utcnow().strftime('%Y%m%d_%H%M')}.sqlite"
            )

        with smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=30) as smtp:
            smtp.login(config.backup_smtp_user, config.backup_smtp_password)
            smtp.send_message(msg)

        config.backup_last_sent_at = datetime.utcnow()
        db.session.commit()
        return True, 'Backup enviado correctamente'
    except Exception as e:
        print(f"⚠️ No se pudo enviar el backup por email: {e}")
        return False, str(e)


# ==================== LANGUAGE ====================

@main.route('/set_language/<lang>')
def set_language(lang):
    """Cambiar el idioma de la aplicación"""
    if lang in ['es', 'en']:
        session['language'] = lang
    return redirect(request.referrer or url_for('main.dashboard'))


# ==================== DASHBOARD & ANALYTICS ====================

@main.route('/')
def index():
    """Página de inicio del dominio: el catálogo para los visitantes, el panel si ya iniciaste sesión."""
    try:
        if User.query.count() == 0:
            return redirect(url_for('main.setup'))
    except Exception:
        return redirect(url_for('main.setup'))
    if current_user.is_authenticated:
        return redirect(url_for('main.dashboard'))
    return redirect(url_for('main.public_catalog'))


@main.route('/dashboard')
@login_required
def dashboard():
    """Dashboard principal con KPIs"""
    # Limpiar órdenes expiradas automáticamente
    cleanup_expired_orders()
    
    config = GlobalConfig.get_singleton()
    
    # Calculate current month boundaries
    now = datetime.utcnow()
    month_start = datetime(now.year, now.month, 1)
    month_end = datetime(now.year, now.month + 1 if now.month < 12 else 1, 1) if now.month < 12 else datetime(now.year + 1, 1, 1)
    
    # KPI 1: Monthly revenue and order count
    month_orders = Order.query.filter(
        Order.date >= month_start,
        Order.date < month_end,
        Order.status != 'Cancelled'
    ).all()
    
    monthly_revenue = sum(o.total_amount_billed or 0.0 for o in month_orders)
    orders_count = len(month_orders)
    
    # KPI 2: Net profit (revenue - production costs - platform fees - expenses)
    monthly_costs = sum(o.total_production_cost for o in month_orders)
    monthly_fees = sum(o.platform_fee_amount for o in month_orders)
    
    # Add expenses from the current month
    month_expenses = Expense.query.filter(
        Expense.date >= month_start,
        Expense.date < month_end
    ).all()
    monthly_expenses_total = sum(e.amount for e in month_expenses)
    
    monthly_profit = monthly_revenue - monthly_costs - monthly_fees - monthly_expenses_total
    
    # KPI 3: Total kg of filament in stock
    total_filament_kg = sum(m.current_weight for m in Material.query.all()) / 1000.0
    
    # KPI 4: Active alerts (low stock + maintenance needed)
    # remaining_percent and needs_maintenance are Python @property, not DB columns,
    # so filtering must happen in Python after fetching all records.
    low_stock_materials = [m for m in Material.query.all() if m.remaining_percent < 15]
    printers_needing_maintenance = [p for p in Printer.query.all() if p.needs_maintenance]
    total_alerts = len(low_stock_materials) + len(printers_needing_maintenance)
    
    # KPI 5: Crecimiento mensual. Se compara "mes en curso hasta hoy" contra el MISMO
    # tramo del mes anterior (antes se comparaba contra el mes anterior completo y el
    # resultado salía casi siempre negativo a mitad de mes).
    last_month_start = datetime(now.year - 1, 12, 1) if now.month == 1 else datetime(now.year, now.month - 1, 1)
    elapsed = now - month_start
    last_month_cutoff = min(last_month_start + elapsed, month_start)

    last_month_orders = Order.query.filter(
        Order.date >= last_month_start,
        Order.date < last_month_cutoff,
        Order.status != 'Cancelled'
    ).all()

    last_month_revenue = sum(o.total_amount_billed or 0.0 for o in last_month_orders)

    if last_month_revenue > 0:
        monthly_growth = ((monthly_revenue - last_month_revenue) / last_month_revenue) * 100
    else:
        monthly_growth = 0 if monthly_revenue == 0 else 100

    # KPI 6: Average order value
    average_order_value = monthly_revenue / orders_count if orders_count > 0 else 0

    # Actividad reciente para el panel
    pending_web_orders = (CustomerOrder.query.filter_by(status='Pendiente')
                          .order_by(CustomerOrder.created_at.desc()).limit(5).all())
    pending_web_count = CustomerOrder.query.filter_by(status='Pendiente').count()
    new_quotes_count = QuoteRequest.query.filter_by(status='Nueva').count()
    recent_orders = Order.query.order_by(Order.date.desc()).limit(6).all()
    in_production_count = Order.query.filter(Order.status.in_(['Pending', 'In Production'])).count()
    materials = sorted(Material.query.all(), key=lambda m: m.remaining_percent)[:6]
    products_count = Product.query.count()
    visible_products_count = Product.query.filter_by(visible=True).count()

    context = {
        'monthly_revenue': round(monthly_revenue, 2),
        'orders_count': orders_count,
        'monthly_profit': round(monthly_profit, 2),
        'monthly_expenses': round(monthly_expenses_total, 2),
        'monthly_costs': round(monthly_costs + monthly_fees, 2),
        'total_filament_kg': round(total_filament_kg, 2),
        'total_alerts': total_alerts,
        'low_stock_count': len(low_stock_materials),
        'maintenance_count': len(printers_needing_maintenance),
        'low_stock_materials': low_stock_materials,
        'printers_needing_maintenance': printers_needing_maintenance,
        'monthly_growth': round(monthly_growth, 1),
        'last_month_revenue': round(last_month_revenue, 2),
        'total_orders': orders_count,
        'average_order_value': round(average_order_value, 2),
        'pending_web_orders': pending_web_orders,
        'pending_web_count': pending_web_count,
        'new_quotes_count': new_quotes_count,
        'recent_orders': recent_orders,
        'in_production_count': in_production_count,
        'materials': materials,
        'products_count': products_count,
        'visible_products_count': visible_products_count,
        'now': now,
        'config': config
    }

    return render_template('dashboard.html', **context)


@main.route('/api/kpis')
@login_required
def api_kpis():
    """API endpoint para KPIs del dashboard"""
    config = GlobalConfig.get_singleton()
    now = datetime.utcnow()
    month_start = datetime(now.year, now.month, 1)
    month_end = datetime(now.year, now.month + 1 if now.month < 12 else 1, 1) if now.month < 12 else datetime(now.year + 1, 1, 1)
    
    month_orders = Order.query.filter(
        Order.date >= month_start,
        Order.date < month_end,
        Order.status != 'Cancelled'
    ).all()
    
    monthly_revenue = sum(o.total_amount_billed or 0.0 for o in month_orders)
    monthly_costs = sum(o.total_production_cost for o in month_orders)
    monthly_fees = sum(o.platform_fee_amount for o in month_orders)
    monthly_profit = monthly_revenue - monthly_costs - monthly_fees
    total_filament_kg = sum(m.current_weight for m in Material.query.all()) / 1000.0
    
    return jsonify({
        'monthly_revenue': round(monthly_revenue, 2),
        'orders_count': len(month_orders),
        'monthly_profit': round(monthly_profit, 2),
        'total_filament_kg': round(total_filament_kg, 2),
        'alerts': sum(1 for m in Material.query.all() if m.remaining_percent < 15) + \
                  sum(1 for p in Printer.query.all() if p.needs_maintenance)
    })


@main.route('/api/chart/revenue-vs-costs')
@login_required
def api_chart_revenue_vs_costs():
    """Gráfico de ingresos vs costos por mes"""
    # Get last 12 months data
    data_by_month = {}
    for i in range(12):
        month_date = datetime.utcnow() - timedelta(days=30 * i)
        month_key = month_date.strftime('%Y-%m')
        if month_key not in data_by_month:
            month_start = datetime(month_date.year, month_date.month, 1)
            month_end = datetime(month_date.year, month_date.month + 1 if month_date.month < 12 else 1, 1) if month_date.month < 12 else datetime(month_date.year + 1, 1, 1)
            
            orders = Order.query.filter(
                Order.date >= month_start,
                Order.date < month_end,
                Order.status != 'Cancelled'
            ).all()
            
            revenue = sum(o.total_amount_billed or 0.0 for o in orders)
            costs = sum(o.total_production_cost for o in orders)
            
            data_by_month[month_key] = {'revenue': revenue, 'costs': costs, 'month': month_date.strftime('%b %y')}
    
    sorted_data = sorted(data_by_month.items())
    labels = [v['month'] for k, v in sorted_data]
    revenues = [v['revenue'] for k, v in sorted_data]
    costs = [v['costs'] for k, v in sorted_data]
    
    return jsonify({
        'labels': labels,
        'datasets': [
            {'label': 'Revenue ($)', 'data': revenues, 'backgroundColor': '#00a65a'},
            {'label': 'Costs ($)', 'data': costs, 'backgroundColor': '#dd4b39'}
        ]
    })


@main.route('/api/chart/cost-breakdown/<int:product_id>')
@login_required
def api_chart_cost_breakdown(product_id):
    """Desglose de costos de un producto específico"""
    product = Product.query.get_or_404(product_id)
    config = GlobalConfig.get_singleton()
    costs = product.calculate_production_cost(config)
    
    total = costs['total']
    labels = ['Material', 'Electricity', 'Depreciation', 'Labor', 'Additional']
    data = [
        costs['material'],
        costs['electricity'],
        costs['depreciation'],
        costs['labor'],
        costs['additional']
    ]
    
    # Calculate percentages
    percentages = [round(x / total * 100, 1) if total > 0 else 0 for x in data]
    
    return jsonify({
        'labels': labels,
        'data': data,
        'percentages': percentages,
        'total': total
    })


@main.route('/api/chart/waste-trends')
@login_required
def api_chart_waste_trends():
    """Gráfico de tendencia de desperdicio mensual"""
    data_by_month = {}
    for i in range(12):
        month_date = datetime.utcnow() - timedelta(days=30 * i)
        month_key = month_date.strftime('%Y-%m')
        
        if month_key not in data_by_month:
            month_start = datetime(month_date.year, month_date.month, 1)
            month_end = datetime(month_date.year, month_date.month + 1 if month_date.month < 12 else 1, 1) if month_date.month < 12 else datetime(month_date.year + 1, 1, 1)
            
            waste_logs = WasteLog.query.filter(
                WasteLog.date >= month_start,
                WasteLog.date < month_end
            ).all()
            
            total_waste_grams = sum(w.weight_wasted or 0.0 for w in waste_logs)
            data_by_month[month_key] = {'waste_grams': total_waste_grams, 'month': month_date.strftime('%b %y')}
    
    sorted_data = sorted(data_by_month.items())
    labels = [v['month'] for k, v in sorted_data]
    waste_data = [v['waste_grams'] for k, v in sorted_data]
    
    return jsonify({
        'labels': labels,
        'datasets': [{
            'label': 'Waste (grams)',
            'data': waste_data,
            'borderColor': '#f39c12',
            'backgroundColor': 'rgba(243, 156, 18, 0.1)',
            'fill': True
        }]
    })


@main.route('/api/chart/product-sales')
@login_required
def api_chart_product_sales():
    """API endpoint para gráfico de ventas por producto"""
    # Get sales by product for the last 12 months
    now = datetime.utcnow()
    twelve_months_ago = now - timedelta(days=365)
    
    # Query all order items in the last 12 months
    order_items = OrderItem.query.join(Order).filter(
        Order.date >= twelve_months_ago,
        Order.status != 'Cancelled'
    ).all()
    
    # Aggregate sales by product
    product_sales = {}
    for item in order_items:
        product_name = item.product.name if item.product else 'Unknown'
        if product_name not in product_sales:
            product_sales[product_name] = {'quantity': 0, 'revenue': 0}
        product_sales[product_name]['quantity'] += item.quantity
        product_sales[product_name]['revenue'] += item.quantity * item.unit_price_sold
    
    # Sort by quantity and take top 10
    sorted_products = sorted(product_sales.items(), key=lambda x: x[1]['quantity'], reverse=True)[:10]
    
    return jsonify({
        'labels': [p[0] for p in sorted_products],
        'quantities': [p[1]['quantity'] for p in sorted_products],
        'revenues': [p[1]['revenue'] for p in sorted_products]
    })


@main.route('/api/chart/sales-by-category')
@login_required
def api_chart_sales_by_category():
    """API endpoint para gráfico de ventas por categoría"""
    now = datetime.utcnow()
    twelve_months_ago = now - timedelta(days=365)
    
    # Query all order items in the last 12 months
    order_items = OrderItem.query.join(Order).join(Product).filter(
        Order.date >= twelve_months_ago,
        Order.status != 'Cancelled'
    ).all()
    
    # Aggregate sales by category
    category_sales = {}
    for item in order_items:
        category = item.product.category if item.product else 'General'
        if category not in category_sales:
            category_sales[category] = {'quantity': 0, 'revenue': 0}
        category_sales[category]['quantity'] += item.quantity
        category_sales[category]['revenue'] += item.quantity * item.unit_price_sold
    
    return jsonify({
        'labels': list(category_sales.keys()),
        'quantities': [category_sales[cat]['quantity'] for cat in category_sales],
        'revenues': [category_sales[cat]['revenue'] for cat in category_sales]
    })


@main.route('/api/chart/weekly-sales-trends')
@login_required
def api_chart_weekly_sales_trends():
    """API endpoint para gráfico de tendencias de ventas semanales"""
    now = datetime.utcnow()
    # Get data for the last 12 weeks
    twelve_weeks_ago = now - timedelta(weeks=12)
    
    # Query all orders in the last 12 weeks
    orders = Order.query.filter(
        Order.date >= twelve_weeks_ago,
        Order.status != 'Cancelled'
    ).all()
    
    # Aggregate sales by week
    weekly_sales = {}
    for order in orders:
        # Get the week number (year-week format)
        week_key = order.date.strftime('%Y-W%U')
        if week_key not in weekly_sales:
            weekly_sales[week_key] = {'revenue': 0, 'quantity': 0}
        for item in order.items:
            weekly_sales[week_key]['revenue'] += item.quantity * item.unit_price_sold
            weekly_sales[week_key]['quantity'] += item.quantity
    
    # Sort by week
    sorted_weeks = sorted(weekly_sales.items())
    
    return jsonify({
        'labels': [week[0] for week in sorted_weeks],
        'revenues': [weekly_sales[week[0]]['revenue'] for week in sorted_weeks],
        'quantities': [weekly_sales[week[0]]['quantity'] for week in sorted_weeks]
    })


@main.route('/api/chart/sales-projection')
@login_required
def api_chart_sales_projection():
    """API endpoint para proyección de ventas basada en datos históricos"""
    now = datetime.utcnow()
    # Get data for the last 6 months for projection
    six_months_ago = now - timedelta(days=180)
    
    # Query all orders in the last 6 months
    orders = Order.query.filter(
        Order.date >= six_months_ago,
        Order.status != 'Cancelled'
    ).all()
    
    # Aggregate sales by month
    monthly_sales = {}
    for order in orders:
        month_key = order.date.strftime('%Y-%m')
        if month_key not in monthly_sales:
            monthly_sales[month_key] = {'revenue': 0, 'quantity': 0}
        for item in order.items:
            monthly_sales[month_key]['revenue'] += item.quantity * item.unit_price_sold
            monthly_sales[month_key]['quantity'] += item.quantity
    
    # Sort by month
    sorted_months = sorted(monthly_sales.items())
    
    # Calculate average monthly revenue for projection
    if len(sorted_months) > 0:
        avg_monthly_revenue = sum(month[1]['revenue'] for month in sorted_months) / len(sorted_months)
        avg_monthly_quantity = sum(month[1]['quantity'] for month in sorted_months) / len(sorted_months)
    else:
        avg_monthly_revenue = 0
        avg_monthly_quantity = 0
    
    # Project next 3 months
    projection_months = []
    projection_revenues = []
    projection_quantities = []
    
    for i in range(1, 4):
        future_date = now + timedelta(days=30 * i)
        future_month = future_date.strftime('%Y-%m')
        projection_months.append(future_month)
        projection_revenues.append(avg_monthly_revenue)
        projection_quantities.append(avg_monthly_quantity)
    
    return jsonify({
        'historical_labels': [month[0] for month in sorted_months],
        'historical_revenues': [monthly_sales[month[0]]['revenue'] for month in sorted_months],
        'historical_quantities': [monthly_sales[month[0]]['quantity'] for month in sorted_months],
        'projection_labels': projection_months,
        'projection_revenues': projection_revenues,
        'projection_quantities': projection_quantities,
        'average_monthly_revenue': avg_monthly_revenue
    })


@main.route('/api/chart/year-over-year')
@login_required
def api_chart_year_over_year():
    """API endpoint para comparación año vs año"""
    now = datetime.utcnow()
    current_year = now.year
    last_year = current_year - 1
    
    # Get data for current year
    current_year_orders = Order.query.filter(
        Order.date >= datetime(current_year, 1, 1),
        Order.date <= datetime(current_year, 12, 31),
        Order.status != 'Cancelled'
    ).all()
    
    # Get data for last year
    last_year_orders = Order.query.filter(
        Order.date >= datetime(last_year, 1, 1),
        Order.date <= datetime(last_year, 12, 31),
        Order.status != 'Cancelled'
    ).all()
    
    # Aggregate by month for current year
    current_year_monthly = {}
    for order in current_year_orders:
        month_key = order.date.strftime('%m')
        if month_key not in current_year_monthly:
            current_year_monthly[month_key] = {'revenue': 0, 'quantity': 0}
        for item in order.items:
            current_year_monthly[month_key]['revenue'] += item.quantity * item.unit_price_sold
            current_year_monthly[month_key]['quantity'] += item.quantity
    
    # Aggregate by month for last year
    last_year_monthly = {}
    for order in last_year_orders:
        month_key = order.date.strftime('%m')
        if month_key not in last_year_monthly:
            last_year_monthly[month_key] = {'revenue': 0, 'quantity': 0}
        for item in order.items:
            last_year_monthly[month_key]['revenue'] += item.quantity * item.unit_price_sold
            last_year_monthly[month_key]['quantity'] += item.quantity
    
    # Create arrays for all months (1-12)
    months = ['01', '02', '03', '04', '05', '06', '07', '08', '09', '10', '11', '12']
    month_names = ['Ene', 'Feb', 'Mar', 'Abr', 'May', 'Jun', 'Jul', 'Ago', 'Sep', 'Oct', 'Nov', 'Dic']
    
    current_year_data = [current_year_monthly.get(m, {'revenue': 0})['revenue'] for m in months]
    last_year_data = [last_year_monthly.get(m, {'revenue': 0})['revenue'] for m in months]
    
    # Calculate growth percentage
    growth_data = []
    for i in range(12):
        if last_year_data[i] > 0:
            growth = ((current_year_data[i] - last_year_data[i]) / last_year_data[i]) * 100
        else:
            growth = 0 if current_year_data[i] == 0 else 100
        growth_data.append(growth)
    
    return jsonify({
        'months': month_names,
        'current_year': current_year_data,
        'last_year': last_year_data,
        'growth': growth_data,
        'current_year_total': sum(current_year_data),
        'last_year_total': sum(last_year_data)
    })


@main.route('/api/chart/monthly-growth')
@login_required
def api_chart_monthly_growth():
    """API endpoint para análisis de crecimiento mensual"""
    now = datetime.utcnow()
    current_month = now.strftime('%Y-%m')
    last_month = (now - timedelta(days=30)).strftime('%Y-%m')
    
    # Get data for current month
    current_month_orders = Order.query.filter(
        Order.date >= datetime(now.year, now.month, 1),
        Order.status != 'Cancelled'
    ).all()
    
    # Get data for last month
    last_month_date = now - timedelta(days=30)
    last_month_orders = Order.query.filter(
        Order.date >= datetime(last_month_date.year, last_month_date.month, 1),
        Order.date < datetime(now.year, now.month, 1),
        Order.status != 'Cancelled'
    ).all()
    
    # Calculate current month revenue
    current_month_revenue = sum(
        item.quantity * item.unit_price_sold
        for order in current_month_orders
        for item in order.items
    )
    
    # Calculate last month revenue
    last_month_revenue = sum(
        item.quantity * item.unit_price_sold
        for order in last_month_orders
        for item in order.items
    )
    
    # Calculate growth percentage
    if last_month_revenue > 0:
        growth_percentage = ((current_month_revenue - last_month_revenue) / last_month_revenue) * 100
    else:
        growth_percentage = 0 if current_month_revenue == 0 else 100
    
    # Get last 6 months for trend
    six_months_ago = now - timedelta(days=180)
    monthly_trend = {}
    
    for i in range(6):
        month_date = now - timedelta(days=30 * i)
        month_key = month_date.strftime('%Y-%m')
        month_orders = Order.query.filter(
            Order.date >= datetime(month_date.year, month_date.month, 1),
            Order.date < datetime(month_date.year, month_date.month, 1) + timedelta(days=32),
            Order.status != 'Cancelled'
        ).all()
        
        monthly_revenue = sum(
            item.quantity * item.unit_price_sold
            for order in month_orders
            for item in order.items
        )
        monthly_trend[month_key] = monthly_revenue
    
    # Sort by month
    sorted_trend = sorted(monthly_trend.items(), reverse=True)
    
    return jsonify({
        'current_month': current_month,
        'current_month_revenue': current_month_revenue,
        'last_month': last_month,
        'last_month_revenue': last_month_revenue,
        'growth_percentage': growth_percentage,
        'trend_labels': [month[0] for month in sorted_trend],
        'trend_revenues': [monthly_trend[month[0]] for month in sorted_trend]
    })


@main.route('/api/chart/product-profit-margin')
@login_required
def api_chart_product_profit_margin():
    """API endpoint para gráfico de margen de ganancia por producto"""
    now = datetime.utcnow()
    twelve_months_ago = now - timedelta(days=365)
    
    # Query all order items in the last 12 months
    order_items = OrderItem.query.join(Order).filter(
        Order.date >= twelve_months_ago,
        Order.status != 'Cancelled'
    ).all()
    
    # Aggregate by product
    product_data = {}
    for item in order_items:
        if not item.product:
            continue
        product_id = item.product.id
        product_name = item.product.name
        
        if product_id not in product_data:
            product_data[product_id] = {
                'name': product_name,
                'revenue': 0,
                'cost': 0,
                'quantity': 0
            }
        
        product_data[product_id]['revenue'] += item.quantity * item.unit_price_sold
        product_data[product_id]['cost'] += item.quantity * item.unit_production_cost_snapshot
        product_data[product_id]['quantity'] += item.quantity
    
    # Calculate profit margins
    product_margins = []
    for product_id, data in product_data.items():
        if data['revenue'] > 0:
            profit = data['revenue'] - data['cost']
            margin_percentage = (profit / data['revenue']) * 100
            product_margins.append({
                'name': data['name'],
                'revenue': data['revenue'],
                'cost': data['cost'],
                'profit': profit,
                'margin_percentage': margin_percentage,
                'quantity': data['quantity']
            })
    
    # Sort by profit and take top 10
    sorted_products = sorted(product_margins, key=lambda x: x['profit'], reverse=True)[:10]
    
    return jsonify({
        'labels': [p['name'] for p in sorted_products],
        'profits': [p['profit'] for p in sorted_products],
        'margins': [p['margin_percentage'] for p in sorted_products],
        'revenues': [p['revenue'] for p in sorted_products]
    })


# ==================== SALES & ORDERS ====================

@main.route('/sales')
@login_required
def sales():
    """Vista de ventas con historial"""
    orders = Order.query.order_by(Order.date.desc()).all()
    customers = Customer.query.all()
    products = Product.query.all()
    config = GlobalConfig.get_singleton()
    
    return render_template('sales.html', 
                          orders=orders, 
                          customers=customers, 
                          products=products,
                          config=config)


@main.route('/api/sales/create', methods=['POST'])
@login_required
def api_sales_create():
    """Crear una nueva orden de venta"""
    try:
        data = request.get_json()
        
        # Validate required fields
        if not data.get('items') or len(data['items']) == 0:
            return jsonify({'error': 'No items in order'}), 400
        
        customer_id = data.get('customer_id')
        customer = Customer.query.get(customer_id) if customer_id else None
        
        # Create or update customer if needed
        if not customer and data.get('customer_name'):
            customer = Customer(
                full_name=data['customer_name'],
                channel=data.get('channel', 'Local'),
                phone=data.get('customer_phone'),
                email=data.get('customer_email')
            )
            db.session.add(customer)
            db.session.flush()
        
        # Create order
        order = Order(
            customer_id=customer.id if customer else None,
            date=datetime.utcnow(),
            status='Pending',
            payment_method=data.get('payment_method', 'Efectivo'),
            platform_fee_percentage=data.get('platform_fee_percentage', 0.0)
        )
        
        config = GlobalConfig.get_singleton()
        total_billed = 0.0
        
        # Process items
        for item_data in data['items']:
            product_id = item_data.get('product_id')
            quantity = item_data.get('quantity', 1)
            unit_price = item_data.get('unit_price')
            
            product = Product.query.get_or_404(product_id)
            
            # Check stock for all materials
            if product.materials:
                # Multi-material support
                for pm in product.materials:
                    required_weight = (pm.weight_grams or 0) * quantity
                    if pm.material and pm.material.current_weight < required_weight:
                        return jsonify({'error': f'Insufficient stock for {pm.material.brand} {pm.material.color} in product {product.name}'}), 400
            else:
                # Legacy single material
                required_weight = (product.slicer_weight or 0) * quantity
                if product.default_material and product.default_material.current_weight < required_weight:
                    return jsonify({'error': f'Insufficient stock for {product.name}'}), 400
            
            # Calculate cost snapshot
            costs = product.calculate_production_cost(config)
            unit_cost = costs['total']
            
            # Create order item
            order_item = OrderItem(
                product_id=product_id,
                quantity=quantity,
                unit_production_cost_snapshot=unit_cost,
                unit_price_sold=unit_price
            )
            order.items.append(order_item)
            
            # Deduct stock immediately - multi-material support
            if product.materials:
                for pm in product.materials:
                    required_weight = (pm.weight_grams or 0) * quantity
                    if pm.material:
                        old_weight = pm.material.current_weight
                        pm.material.current_weight = max(0, (pm.material.current_weight or 0) - required_weight)
            else:
                # Legacy single material
                required_weight = (product.slicer_weight or 0) * quantity
                if product.default_material:
                    old_weight = product.default_material.current_weight
                    product.default_material.current_weight = max(0, (product.default_material.current_weight or 0) - required_weight)
            
            # Update printer hours
            if product.default_printer:
                product.default_printer.accumulated_hours = (product.default_printer.accumulated_hours or 0) + (product.print_time_hours or 0) * quantity
            
            total_billed += unit_price * quantity
        
        order.total_amount_billed = total_billed
        order.status = 'In Production'  # Auto-transition to production
        
        db.session.add(order)
        db.session.commit()
        
        print(f"DEBUG: Order created - ID: {order.id}, Status: {order.status}")
        
        return jsonify({
            'success': True,
            'order_id': order.id,
            'total_billed': order.total_amount_billed,
            'profit': order.net_profit
        }), 201
    
    except Exception as e:
        db.session.rollback()
        print(f"ERROR: Failed to create order - {str(e)}")
        return jsonify({'error': str(e)}), 500


@main.route('/api/sales/list')
@login_required
def api_sales_list():
    """Listar órdenes de venta con filtros"""
    status = request.args.get('status')
    channel = request.args.get('channel')
    date_from = request.args.get('date_from')
    date_to = request.args.get('date_to')
    
    query = Order.query
    
    if status:
        query = query.filter_by(status=status)
    if channel:
        query = query.join(Customer).filter(Customer.channel == channel)
    if date_from:
        query = query.filter(Order.date >= datetime.fromisoformat(date_from))
    if date_to:
        query = query.filter(Order.date <= datetime.fromisoformat(date_to))
    
    orders = query.order_by(Order.date.desc()).all()
    
    return jsonify([{
        'id': o.id,
        'customer': o.customer.full_name if o.customer else 'Counter Sale',
        'date': o.date.isoformat(),
        'status': o.status,
        'amount_billed': o.total_amount_billed,
        'production_cost': o.total_production_cost,
        'profit': o.net_profit,
        'items_count': len(o.items)
    } for o in orders])


@main.route('/api/sales/<int:order_id>/update-status', methods=['POST'])
@login_required
def api_sales_update_status(order_id):
    """Actualizar estado de una orden"""
    order = Order.query.get_or_404(order_id)
    new_status = request.json.get('status')
    
    if new_status not in ['Pending', 'In Production', 'Ready', 'Delivered', 'Cancelled']:
        return jsonify({'error': 'Invalid status'}), 400
    
    order.status = new_status
    db.session.commit()
    
    return jsonify({'success': True, 'status': order.status})


# ==================== PRODUCTS & INVENTORY ====================

@main.route('/inventory')
@login_required
def inventory():
    """Vista de inventario"""
    products = Product.query.all()
    materials = Material.query.order_by(Material.type, Material.color).all()
    printers = Printer.query.order_by(Printer.name).all()
    config = GlobalConfig.get_singleton()

    return render_template('inventory.html',
                          products=products,
                          materials=materials,
                          printers=printers,
                          config=config)


@main.route('/materiales')
@login_required
def materials_page():
    """Rollos de filamento: stock, costo por gramo y desperdicio."""
    materials = Material.query.order_by(Material.type, Material.brand, Material.color).all()
    suppliers = Supplier.query.order_by(Supplier.name).all()
    waste = WasteLog.query.order_by(WasteLog.date.desc()).limit(12).all()
    year_start = datetime(datetime.utcnow().year, 1, 1)
    waste_year = WasteLog.query.filter(WasteLog.date >= year_start).all()
    return render_template('materials.html', materials=materials, suppliers=suppliers, waste=waste,
                           waste_year_g=sum(w.weight_wasted for w in waste_year),
                           waste_year_cost=sum(w.cost_impact for w in waste_year),
                           stock_value=sum(m.current_weight * m.cost_per_gram for m in materials),
                           total_kg=sum(m.current_weight for m in materials) / 1000)


@main.route('/cargar-producto')
@login_required
def quick_add_product():
    """Pantalla simple y mobile-first para cargar productos rápido desde el celular."""
    categories = Category.query.order_by(Category.name).all()
    return render_template('quick_add.html', categories=categories)


@main.route('/api/products')
@login_required
def api_products():
    """Lista de productos con costos"""
    products = Product.query.all()
    config = GlobalConfig.get_singleton()
    
    return jsonify([{
        'id': p.id,
        'name': p.name,
        'category': p.category,
        'description': p.description,
        'retail_price': p.retail_price,
        'slicer_weight': p.slicer_weight,
        'material_cost': p.material_cost,
        'print_time': p.print_time_hours,
        'power_consumption': p.power_consumption,
        'postproc_time': p.post_process_hours,
        'printer_id': p.default_printer_id,
        'material_id': p.default_material_id,
        'additional_costs': p.additional_costs,
        'production_cost': p.calculate_production_cost(config)['total'],
        'suggested_price': p.suggested_price,
        'image_url': p.image_url,
        'thumb_url': _thumb_url(_to_direct_image_url(p.image_url)) if p.image_url else None,
        'colors': p.colors,
        'video_url': p.video_url,
        'dimensions': p.dimensions or '',
        'images': [img.image_url for img in p.images] if hasattr(p, 'images') else [],
        'enable_quantity_discounts': p.enable_quantity_discounts,
        'visible': p.visible,
        'quantity_discounts_json': p.quantity_discounts_json
    } for p in products])


@main.route('/api/products/<int:product_id>')
@login_required
def api_product_detail(product_id):
    """Detalle completo de un producto"""
    product = Product.query.get_or_404(product_id)
    config = GlobalConfig.get_singleton()
    costs = product.calculate_production_cost(config)
    
    return jsonify({
        'id': product.id,
        'name': product.name,
        'slicer_weight': product.slicer_weight,
        'print_time': product.print_time_hours,
        'postproc_time': product.post_process_hours,
        'material': product.default_material.color if product.default_material else None,
        'printer': product.default_printer.name if product.default_printer else None,
        'costs': costs,
        'suggested_price': product.suggested_price,
        'additional_costs': product.additional_costs
    })


@main.route('/api/products/upload-image', methods=['POST'])
@login_required
def api_products_upload_image():
    """Sube una imagen/GIF de producto al servidor (subida rápida desde el celular) y devuelve su URL local."""
    try:
        uploaded_file = request.files.get('file')
        if not uploaded_file or not uploaded_file.filename:
            return jsonify({'error': 'No se recibió ningún archivo'}), 400

        ext = os.path.splitext(uploaded_file.filename)[1].lower()
        if ext not in ALLOWED_PRODUCT_IMAGE_EXTENSIONS:
            return jsonify({'error': f'Formato no permitido ({ext or "?"}). Se acepta: ' + ', '.join(sorted(ALLOWED_PRODUCT_IMAGE_EXTENSIONS))}), 400

        uploaded_file.seek(0, os.SEEK_END)
        size = uploaded_file.tell()
        uploaded_file.seek(0)
        if size > MAX_PRODUCT_IMAGE_SIZE:
            return jsonify({'error': f'El archivo supera el tamaño máximo permitido ({MAX_PRODUCT_IMAGE_SIZE // (1024*1024)}MB)'}), 400

        # Se guarda optimizada (orientación corregida, tamaño razonable) + miniatura para el catálogo
        stored_filename = save_product_image(uploaded_file, _product_image_upload_dir(), ext)

        url = url_for('static', filename=f'uploads/products/{stored_filename}')
        return jsonify({'success': True, 'url': url}), 201
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@main.route('/api/products/create', methods=['POST'])
@login_required
def api_products_create():
    """Crear nuevo producto"""
    try:
        data = request.get_json()

        product = Product(
            name=data['name'],
            category=data.get('category', 'General'),
            description=data.get('description'),
            retail_price=data.get('retail_price', 0),
            slicer_weight=data.get('slicer_weight', 0),
            material_cost=data.get('material_cost', 0),
            print_time_hours=data.get('print_time_hours', 0),
            power_consumption=data.get('power_consumption', 0),
            post_process_hours=data.get('post_process_hours', 0),
            default_material_id=data.get('material_id'),
            default_printer_id=data.get('printer_id'),
            additional_costs=data.get('additional_costs', 0),
            image_url=data.get('image_url'),
            video_url=data.get('video_url') or None,
            dimensions=_clean_dimensions(data.get('dimensions')),
            enable_quantity_discounts=data.get('enable_quantity_discounts', True),
            visible=data.get('visible', True),
            quantity_discounts_json=data.get('quantity_discounts_json'),
            colors_json=_clean_colors(data.get('colors'))
        )
        
        db.session.add(product)
        db.session.flush()  # Flush to get product ID
        
        # Handle multiple materials if provided
        materials_data = data.get('materials', [])
        if materials_data:
            total_weight = 0
            for mat_data in materials_data:
                pm = ProductMaterial(
                    product_id=product.id,
                    material_id=mat_data['material_id'],
                    weight_grams=mat_data['weight_grams']
                )
                db.session.add(pm)
                total_weight += mat_data['weight_grams']
            
            # Update slicer_weight with total from materials
            product.slicer_weight = total_weight
        
        # Handle multiple images if provided
        images_data = data.get('images', [])
        if images_data:
            for i, img_url in enumerate(images_data):
                pi = ProductImage(
                    product_id=product.id,
                    image_url=img_url,
                    sort_order=i
                )
                db.session.add(pi)
            
            # Set legacy image_url to first image for backward compatibility
            product.image_url = images_data[0]
        
        db.session.commit()
        
        return jsonify({'success': True, 'product_id': product.id}), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


@main.route('/api/products/<int:product_id>', methods=['PUT'])
@login_required
def api_products_update(product_id):
    """Actualizar producto existente"""
    try:
        product = Product.query.get_or_404(product_id)
        data = request.get_json()

        # Recordar las imágenes en uso antes de aplicar los cambios, para poder
        # liberar del disco las que se suban localmente y luego se reemplacen.
        old_image_urls = set(filter(None, [product.image_url] + [img.image_url for img in product.images]))

        product.name = data.get('name', product.name)
        product.category = data.get('category', product.category)
        product.description = data.get('description', product.description)
        product.retail_price = data.get('retail_price', product.retail_price)
        product.slicer_weight = data.get('slicer_weight', product.slicer_weight)
        product.material_cost = data.get('material_cost', product.material_cost)
        product.print_time_hours = data.get('print_time_hours', product.print_time_hours)
        product.power_consumption = data.get('power_consumption', product.power_consumption)
        product.post_process_hours = data.get('post_process_hours', product.post_process_hours)
        product.default_material_id = data.get('material_id', product.default_material_id)
        product.default_printer_id = data.get('printer_id', product.default_printer_id)
        product.additional_costs = data.get('additional_costs', product.additional_costs)
        product.image_url = data.get('image_url', product.image_url)
        product.video_url = data.get('video_url', product.video_url)
        if 'dimensions' in data:
            product.dimensions = _clean_dimensions(data.get('dimensions'))
        product.enable_quantity_discounts = data.get('enable_quantity_discounts', product.enable_quantity_discounts)
        if 'colors' in data:
            product.colors_json = _clean_colors(data.get('colors'))
        product.visible = data.get('visible', product.visible)
        product.quantity_discounts_json = data.get('quantity_discounts_json')
        
        # Handle multiple materials
        materials_data = data.get('materials', [])
        if materials_data:
            # Delete existing materials
            ProductMaterial.query.filter_by(product_id=product.id).delete()
            
            total_weight = 0
            for mat_data in materials_data:
                pm = ProductMaterial(
                    product_id=product.id,
                    material_id=mat_data['material_id'],
                    weight_grams=mat_data['weight_grams']
                )
                db.session.add(pm)
                total_weight += mat_data['weight_grams']
            
            product.slicer_weight = total_weight
        
        # Handle multiple images
        images_data = data.get('images', [])
        if images_data:
            # Delete existing images
            ProductImage.query.filter_by(product_id=product.id).delete()
            
            for i, img_url in enumerate(images_data):
                pi = ProductImage(
                    product_id=product.id,
                    image_url=img_url,
                    sort_order=i
                )
                db.session.add(pi)
            
            product.image_url = images_data[0]

        db.session.commit()

        # Liberar del disco las imágenes locales que ya no quedaron referenciadas
        new_image_urls = set(filter(None, [product.image_url] + images_data))
        for old_url in old_image_urls - new_image_urls:
            _delete_local_product_image(old_url)

        return jsonify({'success': True}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


@main.route('/api/products/<int:product_id>', methods=['DELETE'])
@login_required
def api_products_delete(product_id):
    """Eliminar producto"""
    try:
        product = Product.query.get_or_404(product_id)
        image_urls_to_check = set(filter(None, [product.image_url] + [img.image_url for img in product.images]))

        db.session.delete(product)
        db.session.commit()

        for url in image_urls_to_check:
            _delete_local_product_image(url)

        return jsonify({'success': True}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


@main.route('/api/materials')
@login_required
def api_materials():
    """Lista de materiales en stock"""
    materials = Material.query.all()
    
    return jsonify([{
        'id': m.id,
        'brand': m.brand,
        'type': m.type,
        'color': m.color,
        'total_weight': m.total_weight,
        'current_weight': m.current_weight,
        'remaining_percent': m.remaining_percent,
        'cost_per_gram': m.cost_per_gram,
        'status': m.stock_status,
        'purchase_cost': m.purchase_cost,
        'color_hex': m.color_hex
    } for m in materials])


@main.route('/api/materials/create', methods=['POST'])
@login_required
def api_materials_create():
    """Crear nuevo material"""
    try:
        data = request.get_json() or {}
        if not (str(data.get('brand') or '').strip() and str(data.get('type') or '').strip() and str(data.get('color') or '').strip()):
            return jsonify({'error': 'Completá marca, tipo y color'}), 400

        material = Material(
            brand=str(data['brand']).strip()[:120],
            type=str(data['type']).strip()[:50],
            color=str(data['color']).strip()[:50],
            color_hex=_clean_hex(data.get('color_hex')),
            total_weight=float(data.get('total_weight') or 1000),
            current_weight=float(data.get('current_weight') if data.get('current_weight') not in (None, '') else data.get('total_weight') or 1000),
            purchase_cost=float(data.get('purchase_cost') or 0),
            supplier_id=data.get('supplier_id') or None
        )

        db.session.add(material)
        db.session.flush()
        # Opcional: anotar la compra del rollo como gasto en el mismo paso
        if data.get('register_expense') and material.purchase_cost > 0:
            db.session.add(Expense(
                date=datetime.utcnow(), category='Filamento',
                description=f"Rollo {material.brand} {material.type} {material.color}",
                amount=material.purchase_cost, material_id=material.id
            ))
        db.session.commit()
        
        return jsonify({'success': True, 'material_id': material.id}), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


@main.route('/api/materials/<int:material_id>')
@login_required
def api_material_detail(material_id):
    """Detalle de un material"""
    material = Material.query.get_or_404(material_id)
    
    return jsonify({
        'id': material.id,
        'brand': material.brand,
        'type': material.type,
        'color': material.color,
        'total_weight': material.total_weight,
        'current_weight': material.current_weight,
        'remaining_percent': material.remaining_percent,
        'cost_per_gram': material.cost_per_gram,
        'status': material.stock_status,
        'purchase_cost': material.purchase_cost,
        'supplier_id': material.supplier_id,
        'color_hex': material.color_hex
    })


@main.route('/api/materials/<int:material_id>', methods=['PUT'])
@login_required
def api_materials_update(material_id):
    """Actualizar material existente"""
    try:
        material = Material.query.get_or_404(material_id)
        data = request.get_json()
        
        material.brand = data.get('brand', material.brand)
        material.type = data.get('type', material.type)
        material.color = data.get('color', material.color)
        material.total_weight = data.get('total_weight', material.total_weight)
        material.current_weight = data.get('current_weight', material.current_weight)
        material.purchase_cost = data.get('purchase_cost', material.purchase_cost)
        material.supplier_id = data.get('supplier_id', material.supplier_id)
        if 'color_hex' in data:
            material.color_hex = _clean_hex(data.get('color_hex'))

        db.session.commit()
        
        return jsonify({'success': True})
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


@main.route('/api/materials/<int:material_id>', methods=['DELETE'])
@login_required
def api_materials_delete(material_id):
    """Eliminar material"""
    try:
        material = Material.query.get_or_404(material_id)
        
        # Check if material is used in any product
        product_materials = ProductMaterial.query.filter_by(material_id=material_id).all()
        if product_materials:
            return jsonify({'error': 'No se puede eliminar el material porque está siendo usado en productos'}), 400
        
        db.session.delete(material)
        db.session.commit()
        
        return jsonify({'success': True})
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


# ==================== WASTE TRACKING ====================

@main.route('/api/waste/log', methods=['POST'])
@login_required
def api_waste_log():
    """Registrar desperdicio"""
    try:
        data = request.get_json()
        
        material = Material.query.get_or_404(data['material_id'])
        waste_grams = data.get('weight_wasted', 0)
        
        # Deduct from stock
        material.current_weight = max(0, material.current_weight - waste_grams)
        
        # Log the waste
        waste_log = WasteLog(
            material_id=data['material_id'],
            weight_wasted=waste_grams,
            reason=data.get('reason', 'Unspecified failure')
        )
        
        db.session.add(waste_log)
        db.session.commit()
        
        return jsonify({
            'success': True,
            'cost_impact': waste_log.cost_impact,
            'remaining_weight': material.current_weight
        }), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


# ==================== USER MANAGEMENT ====================

@main.route('/users')
@login_required
@admin_required
def user_management():
    """Página de gestión de usuarios"""
    users = User.query.order_by(User.created_at.desc()).all()
    return render_template('user_management.html', users=users)


@main.route('/api/users')
@login_required
@admin_required
def api_users_list():
    """Listar usuarios"""
    users = User.query.order_by(User.created_at.desc()).all()
    return jsonify([{
        'id': u.id,
        'username': u.username,
        'role': u.role,
        'is_first_login': u.is_first_login,
        'created_at': u.created_at.isoformat()
    } for u in users])


@main.route('/api/users/<int:user_id>')
@login_required
@admin_required
def api_user_get(user_id):
    """Obtener usuario por ID"""
    user = User.query.get_or_404(user_id)
    return jsonify({
        'id': user.id,
        'username': user.username,
        'role': user.role,
        'is_first_login': user.is_first_login,
        'created_at': user.created_at.isoformat()
    })


@main.route('/api/users/create', methods=['POST'])
@login_required
@admin_required
def api_user_create():
    """Crear nuevo usuario"""
    try:
        data = request.get_json() or {}
        username = str(data.get('username') or '').strip()[:80]
        password = data.get('password') or ''

        if not username or not password:
            return jsonify({'error': 'Usuario y contraseña son requeridos'}), 400
        if len(password) < 6:
            return jsonify({'error': 'La contraseña tiene que tener al menos 6 caracteres'}), 400

        # Verificar si el usuario ya existe
        if User.query.filter_by(username=username).first():
            return jsonify({'error': 'El usuario ya existe'}), 400

        user = User(
            username=username,
            role=data.get('role') if data.get('role') in ('admin', 'vendedor') else 'vendedor'
        )
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        
        return jsonify({'success': True, 'user_id': user.id}), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


@main.route('/api/users/<int:user_id>', methods=['PUT'])
@login_required
@admin_required
def api_user_update(user_id):
    """Actualizar usuario"""
    try:
        user = User.query.get_or_404(user_id)
        data = request.get_json()
        
        if data.get('username'):
            # Verificar si el nuevo username ya existe
            existing = User.query.filter_by(username=data['username']).first()
            if existing and existing.id != user_id:
                return jsonify({'error': 'El usuario ya existe'}), 400
            user.username = data['username']
        
        if data.get('role') in ('admin', 'vendedor') and data['role'] != user.role:
            if user.role == 'admin' and User.query.filter_by(role='admin').count() <= 1:
                return jsonify({'error': 'Tiene que quedar al menos un administrador'}), 400
            if user.id == current_user.id:
                return jsonify({'error': 'No podés cambiar tu propio rol'}), 400
            user.role = data['role']

        if data.get('password'):
            if len(data['password']) < 6:
                return jsonify({'error': 'La contraseña tiene que tener al menos 6 caracteres'}), 400
            user.set_password(data['password'])
        
        db.session.commit()
        return jsonify({'success': True})
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


@main.route('/api/users/<int:user_id>', methods=['DELETE'])
@login_required
@admin_required
def api_user_delete(user_id):
    """Eliminar usuario"""
    try:
        user = User.query.get_or_404(user_id)
        
        if user.id == current_user.id:
            return jsonify({'error': 'No podés eliminar tu propio usuario'}), 400
        if user.role == 'admin' and User.query.filter_by(role='admin').count() <= 1:
            return jsonify({'error': 'Tiene que quedar al menos un administrador'}), 400
        
        db.session.delete(user)
        db.session.commit()
        return jsonify({'success': True})
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


# ==================== CUSTOMER ORDERS ====================

@main.route('/customer-orders')
@login_required
def customer_orders():
    """Página de gestión de órdenes de clientes"""
    orders = CustomerOrder.query.order_by(CustomerOrder.created_at.desc()).all()
    return render_template('customer_orders.html', orders=orders, now_utc=datetime.utcnow())


@main.route('/api/customer-orders/<int:order_id>/confirm', methods=['POST'])
@login_required
def api_customer_order_confirm(order_id):
    """Confirmar orden de cliente y convertirla en venta"""
    try:
        customer_order = CustomerOrder.query.get_or_404(order_id)
        if customer_order.status != 'Pendiente':
            return jsonify({'error': 'Solo se pueden confirmar órdenes pendientes'}), 400
        
        # Crear o actualizar cliente
        customer = Customer.query.filter_by(phone=customer_order.customer_phone).first()
        if not customer:
            customer = Customer(
                full_name=customer_order.customer_name,
                channel='Web',
                phone=customer_order.customer_phone,
                email=customer_order.customer_email
            )
            db.session.add(customer)
            db.session.flush()
        
        # Crear orden de venta
        order = Order(
            customer_id=customer.id,
            date=datetime.utcnow(),
            status='In Production',
            payment_method='Efectivo',
            platform_fee_percentage=0.0
        )
        
        config = GlobalConfig.get_singleton()
        total_billed = 0.0
        
        # Procesar items de la orden de cliente
        for item in customer_order.items:
            product_id = item.get('product_id')
            quantity = item.get('quantity', 1)
            unit_price = item.get('unit_price')
            
            product = Product.query.get_or_404(product_id)
            
            # Verificar stock para todos los materiales
            if product.materials:
                for pm in product.materials:
                    required_weight = (pm.weight_grams or 0) * quantity
                    if pm.material and pm.material.current_weight < required_weight:
                        return jsonify({'error': f'Stock insuficiente para {pm.material.brand} {pm.material.color} en producto {product.name}'}), 400
            else:
                required_weight = (product.slicer_weight or 0) * quantity
                if product.default_material and product.default_material.current_weight < required_weight:
                    return jsonify({'error': f'Stock insuficiente para {product.name}'}), 400
            
            # Calcular costo snapshot
            costs = product.calculate_production_cost(config)
            unit_cost = costs['total']
            
            # Crear item de orden
            order_item = OrderItem(
                product_id=product_id,
                quantity=quantity,
                unit_production_cost_snapshot=unit_cost,
                unit_price_sold=unit_price
            )
            order.items.append(order_item)
            
            # Deduct stock - soporte multi-material
            if product.materials:
                for pm in product.materials:
                    required_weight = (pm.weight_grams or 0) * quantity
                    if pm.material:
                        old_weight = pm.material.current_weight
                        pm.material.current_weight = max(0, (pm.material.current_weight or 0) - required_weight)
            else:
                required_weight = (product.slicer_weight or 0) * quantity
                if product.default_material:
                    old_weight = product.default_material.current_weight
                    product.default_material.current_weight = max(0, (product.default_material.current_weight or 0) - required_weight)
            
            # Actualizar horas de impresora
            if product.default_printer:
                product.default_printer.accumulated_hours = (product.default_printer.accumulated_hours or 0) + (product.print_time_hours or 0) * quantity
            
            total_billed += unit_price * quantity
        
        order.total_amount_billed = total_billed
        
        # Actualizar estado de la orden de cliente
        customer_order.status = 'Confirmada'
        
        db.session.add(order)
        db.session.commit()
        
        return jsonify({'success': True, 'order_id': order.id})
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


@main.route('/api/customer-orders/<int:order_id>/cancel', methods=['POST'])
@login_required
def api_customer_order_cancel(order_id):
    """Cancelar orden de cliente"""
    try:
        order = CustomerOrder.query.get_or_404(order_id)
        if order.status != 'Pendiente':
            return jsonify({'error': 'Solo se pueden cancelar órdenes pendientes'}), 400

        order.status = 'Cancelada'
        order.tracking_status = 'Cancelada'
        db.session.commit()
        return jsonify({'success': True})
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


@main.route('/api/customer-orders/<int:order_id>/tracking-status', methods=['POST'])
@login_required
def api_customer_order_update_tracking(order_id):
    """Actualizar el estado de seguimiento visible para el cliente (Recibido, En cola, Imprimiendo, etc.)"""
    try:
        order = CustomerOrder.query.get_or_404(order_id)
        data = request.get_json() or {}
        new_status = data.get('tracking_status')

        valid_statuses = TRACKING_STEPS + ['Cancelada']
        if new_status not in valid_statuses:
            return jsonify({'error': f'Estado inválido. Debe ser uno de: {", ".join(valid_statuses)}'}), 400

        if not order.tracking_code:
            order.tracking_code = _generate_tracking_code()

        changed = order.tracking_status != new_status
        order.tracking_status = new_status
        db.session.commit()

        # Aviso por email al cliente (si está activado en Configuración y dejó su email)
        config = GlobalConfig.get_singleton()
        will_email = bool(changed and config.customer_email_enabled and order.customer_email
                          and new_status in STATUS_EMAIL_COPY and config.backup_smtp_user and config.backup_smtp_password)
        if will_email:
            notify_customer_status(current_app._get_current_object(), order.id,
                                   url_for('main.track_order', code=order.tracking_code, _external=True), TRACKING_STEPS)
        return jsonify({'success': True, 'tracking_status': order.tracking_status,
                        'tracking_code': order.tracking_code, 'emailed': will_email})
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


@main.route('/api/customer-orders/<int:order_id>', methods=['DELETE'])
@login_required
def api_customer_order_delete(order_id):
    """Eliminar orden de cliente"""
    try:
        order = CustomerOrder.query.get_or_404(order_id)
        db.session.delete(order)
        db.session.commit()
        return jsonify({'success': True})
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


# ==================== EXPENSES / GASTOS ====================

@main.route('/expenses')
@login_required
def expenses():
    """Página de gestión de gastos"""
    expenses = Expense.query.order_by(Expense.date.desc()).all()
    materials = Material.query.all()
    now = datetime.utcnow()
    month_start = datetime(now.year, now.month, 1)
    prev_start = datetime(now.year - 1, 12, 1) if now.month == 1 else datetime(now.year, now.month - 1, 1)
    year_start = datetime(now.year, 1, 1)
    this_month = sum(e.amount for e in expenses if e.date >= month_start)
    last_month = sum(e.amount for e in expenses if prev_start <= e.date < month_start)
    this_year = [e for e in expenses if e.date >= year_start]
    by_category = {}
    for e in this_year:
        by_category[e.category] = by_category.get(e.category, 0) + e.amount
    by_category = sorted(by_category.items(), key=lambda kv: kv[1], reverse=True)
    months_with_data = len({(e.date.year, e.date.month) for e in this_year}) or 1
    categories = ['Filamento', 'Repuestos', 'Electricidad', 'Herramientas', 'Packaging', 'Envíos', 'Publicidad', 'Otros']
    categories += sorted({e.category for e in expenses if e.category and e.category not in categories})
    return render_template('expenses.html', expenses=expenses, materials=materials,
                           this_month=this_month, last_month=last_month,
                           year_total=sum(e.amount for e in this_year),
                           monthly_avg=sum(e.amount for e in this_year) / months_with_data,
                           by_category=by_category, expense_categories=categories)


@main.route('/categories')
@login_required
def categories_page():
    """Página de gestión de categorías"""
    categories = Category.query.order_by(Category.id).all()
    counts = dict(db.session.query(Product.category, db.func.count(Product.id)).group_by(Product.category).all())
    known = {c.name for c in categories}
    orphan = sorted((name, n) for name, n in counts.items() if name and name not in known)
    return render_template('categories.html', categories=categories, counts=counts, orphan=orphan)


@main.route('/api/expenses')
@login_required
def api_expenses_list():
    """Listar gastos con filtros"""
    category = request.args.get('category')
    date_from = request.args.get('date_from')
    date_to = request.args.get('date_to')
    
    query = Expense.query
    
    if category:
        query = query.filter(Expense.category == category)
    if date_from:
        query = query.filter(Expense.date >= datetime.strptime(date_from, '%Y-%m-%d'))
    if date_to:
        query = query.filter(Expense.date <= datetime.strptime(date_to, '%Y-%m-%d'))
    
    expenses = query.order_by(Expense.date.desc()).all()
    
    return jsonify([{
        'id': e.id,
        'date': e.date.strftime('%Y-%m-%d %H:%M'),
        'category': e.category,
        'description': e.description,
        'amount': e.amount,
        'supplier': e.supplier.name if e.supplier else None,
        'material': f"{e.material.brand} {e.material.color}" if e.material else None,
        'receipt_url': e.receipt_url,
        'notes': e.notes
    } for e in expenses])


@main.route('/api/expenses/create', methods=['POST'])
@login_required
def api_expenses_create():
    """Crear nuevo gasto"""
    try:
        data = request.get_json()
        
        expense = Expense(
            date=datetime.strptime(data['date'], '%Y-%m-%d') if data.get('date') else datetime.utcnow(),
            category=data['category'],
            description=data['description'],
            amount=data['amount'],
            supplier_id=data.get('supplier_id'),
            material_id=data.get('material_id'),
            receipt_url=data.get('receipt_url'),
            notes=data.get('notes')
        )
        
        db.session.add(expense)
        db.session.commit()
        
        return jsonify({'success': True, 'expense_id': expense.id}), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


@main.route('/api/expenses/<int:expense_id>', methods=['DELETE'])
@login_required
def api_expenses_delete(expense_id):
    """Eliminar un gasto"""
    try:
        expense = Expense.query.get_or_404(expense_id)
        db.session.delete(expense)
        db.session.commit()
        return jsonify({'success': True})
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


# ==================== CATALOG EXPORT ====================

@main.route('/catalogo/export')
@login_required
def catalog_export():
    """Exportar catálogo estático como HTML"""
    products = Product.query.all()
    config = GlobalConfig.get_singleton()
    
    html = f"""<!DOCTYPE html>
<html lang="es">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Catálogo de Productos - Taller 3D</title>
    <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.1.3/dist/css/bootstrap.min.css" rel="stylesheet">
    <style>
        body {{ padding: 20px; background-color: #f8f9fa; }}
        .product-card {{ 
            background: white; 
            border-radius: 10px; 
            padding: 20px; 
            margin-bottom: 20px; 
            box-shadow: 0 2px 10px rgba(0,0,0,0.1); 
            transition: transform 0.2s;
        }}
        .product-card:hover {{ transform: translateY(-5px); }}
        .product-image {{ 
            width: 100%; 
            height: 200px; 
            object-fit: cover; 
            border-radius: 8px; 
            margin-bottom: 15px;
            background-color: #e9ecef;
            display: flex;
            align-items: center;
            justify-content: center;
            color: #6c757d;
            overflow: hidden;
        }}
        .product-image img {{
            width: 100%;
            height: 100%;
            object-fit: cover;
            max-width: 100%;
            max-height: 200px;
        }}
        .price {{ 
            font-size: 1.5em; 
            font-weight: bold; 
            color: #28a745; 
        }}
        .header {{ 
            text-align: center; 
            margin-bottom: 40px; 
            padding: 30px;
            background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            color: white;
            border-radius: 15px;
        }}
        .info-badge {{
            display: inline-block;
            padding: 5px 10px;
            background-color: #e9ecef;
            border-radius: 20px;
            margin: 5px;
            font-size: 0.9em;
        }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>🎨 Catálogo de Productos 3D</h1>
            <p>Impresiones de alta calidad a medida</p>
            <small>Generado el {datetime.now().strftime('%d/%m/%Y %H:%M')}</small>
        </div>
        
        <div class="row">
"""
    
    for product in products:
        costs = product.calculate_production_cost(config)
        image_html = f'<img src="{product.image_url}" alt="{product.name}">' if product.image_url else '<span>Sin imagen</span>'
        description_html = f'<p class="text-muted small">{product.description}</p>' if product.description else ''
        
        # Calcular precios mayoristas
        price_5 = product.get_wholesale_price(5)
        price_10 = product.get_wholesale_price(10)
        price_25 = product.get_wholesale_price(25)
        
        html += f"""
            <div class="col-md-4 col-sm-6">
                <div class="product-card">
                    <div class="product-image">
                        {image_html}
                    </div>
                    <h4>{product.name}</h4>
                    {description_html}
                    <p class="price">${product.retail_price if product.retail_price > 0 else product.suggested_price:.2f} <small class="text-muted">(1 unidad)</small></p>
                    <div class="mt-3">
                        <span class="info-badge">⚖️ {product.slicer_weight}g</span>
                        <span class="info-badge">⏱️ {product.print_time_hours:.1f}h</span>
                        <span class="info-badge">🔧 {product.default_material.color if product.default_material else 'N/A'}</span>
                    </div>
                    <div class="mt-3">
                        <p class="small mb-1"><strong>Precios por cantidad:</strong></p>
                        <div class="small">
                            <span class="badge bg-secondary">+5: ${price_5:.2f}</span>
                            <span class="badge bg-secondary">+10: ${price_10:.2f}</span>
                            <span class="badge bg-secondary">+25: ${price_25:.2f}</span>
                        </div>
                    </div>
                    <p class="text-muted mt-2 small">
                        Costo de producción: ${costs['total']:.2f}
                    </p>
                </div>
            </div>
"""
    
    html += """
        </div>
        
        <footer class="text-center mt-5 mb-3 text-muted">
            <p>Taller de Impresión 3D - Contáctenos para pedidos personalizados</p>
        </footer>
    </div>
</body>
</html>
"""
    
    response = Response(html, mimetype='text/html')
    response.headers['Content-Disposition'] = 'attachment; filename=catalogo_productos.html'
    return response


# ==================== CONFIGURATION ====================

@main.route('/config')
@login_required
@admin_required
def config_page():
    """Página de configuración"""
    config = GlobalConfig.get_singleton()
    suppliers = Supplier.query.all()
    printers = Printer.query.all()
    maintenance_logs = MaintenanceLog.query.order_by(MaintenanceLog.date.desc()).limit(20).all()
    materials = Material.query.all()
    
    return render_template('config.html', 
                          config=config,
                          suppliers=suppliers,
                          printers=printers,
                          maintenance_logs=maintenance_logs,
                          materials=materials)


@main.route('/api/config/update', methods=['POST'])
@login_required
@admin_required
def api_config_update():
    """Actualizar configuración global"""
    try:
        config = GlobalConfig.get_singleton()
        data = request.get_json()
        
        if 'kwh_cost' in data:
            config.kwh_cost = data['kwh_cost']
        if 'labor_hour_cost' in data:
            config.labor_hour_cost = data['labor_hour_cost']
        if 'base_profit_margin' in data:
            config.base_profit_margin = data['base_profit_margin']
        if 'fail_margin_multiplier' in data:
            config.fail_margin_multiplier = data['fail_margin_multiplier']
        if 'wholesale_discounts_json' in data:
            config.wholesale_discounts_json = data['wholesale_discounts_json']
        if 'payment_methods_json' in data:
            config.payment_methods_json = data['payment_methods_json']
        if 'company_name' in data:
            config.company_name = data['company_name']
        if 'company_logo_url' in data:
            config.company_logo_url = data['company_logo_url']
        if 'instagram_url' in data:
            config.instagram_url = data['instagram_url']
        if 'whatsapp_url' in data:
            config.whatsapp_url = data['whatsapp_url']
        if 'telegram_bot_token' in data:
            config.telegram_bot_token = data['telegram_bot_token']
        if 'telegram_chat_id' in data:
            config.telegram_chat_id = data['telegram_chat_id']
        if 'telegram_notify_enabled' in data:
            config.telegram_notify_enabled = bool(data['telegram_notify_enabled'])
        if 'backup_email_to' in data:
            config.backup_email_to = data['backup_email_to']
        if 'backup_smtp_user' in data:
            config.backup_smtp_user = data['backup_smtp_user']
        if data.get('backup_smtp_password'):
            # Vacío = mantener la guardada (la contraseña ya no se muestra en la página)
            config.backup_smtp_password = data['backup_smtp_password'].replace(' ', '')
        if 'customer_email_enabled' in data:
            config.customer_email_enabled = bool(data['customer_email_enabled'])
        if 'backup_enabled' in data:
            config.backup_enabled = bool(data['backup_enabled'])

        db.session.commit()

        return jsonify({'success': True})
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


@main.route('/api/config/test-backup', methods=['POST'])
@login_required
@admin_required
def api_config_test_backup():
    """Envía un backup de prueba de la base de datos ahora mismo."""
    config = GlobalConfig.get_singleton()
    ok, message = send_backup_email(config=config, force=True)
    if ok:
        return jsonify({'success': True, 'message': message, 'sent_at': config.backup_last_sent_at.isoformat() if config.backup_last_sent_at else None})
    return jsonify({'error': message}), 400


@main.route('/api/config/test-telegram', methods=['POST'])
@login_required
@admin_required
def api_config_test_telegram():
    """Envía un mensaje de prueba a Telegram con la configuración guardada."""
    config = GlobalConfig.get_singleton()

    if not config.telegram_bot_token or not config.telegram_chat_id:
        return jsonify({'error': 'Cargá el token del bot y el Chat ID antes de probar.'}), 400

    ok = send_telegram_message(
        "✅ <b>¡Todo listo!</b>\nAsí se van a ver los avisos de pedidos nuevos.",
        config=config,
        force=True,
        queue_on_fail=False
    )

    if ok:
        return jsonify({'success': True})
    return jsonify({'error': 'No se pudo enviar el mensaje. Revisá el token del bot y el Chat ID.'}), 400


@main.route('/api/printers')
@login_required
def api_printers():
    """Lista de impresoras"""
    printers = Printer.query.all()
    
    return jsonify([{
        'id': p.id,
        'name': p.name,
        'power_consumption': p.power_consumption,
        'purchase_price': p.purchase_price,
        'estimated_lifespan': p.estimated_lifespan,
        'accumulated_hours': p.accumulated_hours,
        'status': p.status,
        'depreciation_per_hour': p.depreciation_per_hour,
        'needs_maintenance': p.needs_maintenance
    } for p in printers])


@main.route('/api/categories', methods=['GET', 'POST'])
def api_categories():
    """Lista o crea categorías"""
    if request.method == 'GET':
        categories = Category.query.all()
        return jsonify([{
            'id': c.id,
            'name': c.name,
            'description': c.description
        } for c in categories])
    elif request.method == 'POST':
        if not current_user.is_authenticated:
            return jsonify({'error': 'No autorizado'}), 401
        try:
            data = request.get_json() or {}
            name = str(data.get('name') or '').strip()[:100]
            if not name:
                return jsonify({'error': 'Poné un nombre'}), 400
            if Category.query.filter_by(name=name).first():
                return jsonify({'error': f'Ya existe la categoría "{name}"'}), 400
            category = Category(
                name=name,
                description=data.get('description', '')
            )
            db.session.add(category)
            db.session.commit()
            return jsonify({'success': True, 'id': category.id})
        except Exception as e:
            db.session.rollback()
            return jsonify({'error': str(e)}), 400


@main.route('/api/categories/<int:category_id>', methods=['PUT', 'DELETE'])
@login_required
def api_category_detail(category_id):
    """Actualiza o elimina una categoría"""
    category = Category.query.get_or_404(category_id)
    
    if request.method == 'PUT':
        try:
            data = request.get_json() or {}
            new_name = str(data.get('name') or category.name).strip()[:100]
            if not new_name:
                return jsonify({'error': 'El nombre no puede quedar vacío'}), 400
            clash = Category.query.filter(Category.name == new_name, Category.id != category.id).first()
            if clash:
                return jsonify({'error': f'Ya existe la categoría "{new_name}"'}), 400
            old_name = category.name
            category.name = new_name
            category.description = data.get('description', category.description)
            # Los productos guardan la categoría como texto: se renombran también
            moved = 0
            if old_name != new_name:
                moved = Product.query.filter_by(category=old_name).update({'category': new_name})
            db.session.commit()
            return jsonify({'success': True, 'products_updated': moved})
        except Exception as e:
            db.session.rollback()
            return jsonify({'error': str(e)}), 400
    elif request.method == 'DELETE':
        try:
            # Los productos de esta categoría pasan a la que se indique (o a "General")
            target = (request.args.get('move_to') or 'General').strip()[:100] or 'General'
            moved = Product.query.filter_by(category=category.name).update({'category': target})
            db.session.delete(category)
            db.session.commit()
            return jsonify({'success': True, 'products_moved': moved, 'moved_to': target})
        except Exception as e:
            db.session.rollback()
            return jsonify({'error': str(e)}), 400


@main.route('/api/printers/create', methods=['POST'])
@login_required
def api_printers_create():
    """Crear nueva impresora"""
    try:
        data = request.get_json()
        
        printer = Printer(
            name=data['name'],
            power_consumption=data.get('power_consumption', 180),
            purchase_price=data.get('purchase_price', 0),
            estimated_lifespan=data.get('estimated_lifespan', 5000),
            status=data.get('status', 'Active')
        )
        
        db.session.add(printer)
        db.session.commit()
        
        return jsonify({'success': True, 'printer_id': printer.id}), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


@main.route('/api/maintenance/log', methods=['POST'])
@login_required
def api_maintenance_log():
    """Registrar mantenimiento"""
    try:
        data = request.get_json()
        
        printer = Printer.query.get_or_404(data['printer_id'])
        
        maintenance = MaintenanceLog(
            printer_id=data['printer_id'],
            description=data.get('description', ''),
            cost=data.get('cost', 0)
        )
        
        printer.last_maintenance = datetime.utcnow()
        
        db.session.add(maintenance)
        db.session.commit()
        
        return jsonify({'success': True}), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


# ==================== PUBLIC CATALOG ====================

def cleanup_expired_orders():
    """Eliminar órdenes de clientes expiradas automáticamente"""
    expired_orders = CustomerOrder.query.filter(
        CustomerOrder.status == 'Pendiente',
        CustomerOrder.expires_at < datetime.utcnow()
    ).all()
    
    for order in expired_orders:
        db.session.delete(order)
    
    if expired_orders:
        db.session.commit()
        print(f"DEBUG: Deleted {len(expired_orders)} expired customer orders")
    
    return len(expired_orders)


def _to_direct_image_url(url):
    """Convierte links para compartir de Google Drive / OneDrive en links de imagen directa.
    Réplica en Python de convertToDirectImageUrl() (public_catalog.html) para poder usarla
    en el <head> (og:image), donde no corre JavaScript."""
    if not url:
        return url
    if 'drive.google.com/file/d/' in url:
        import re
        match = re.search(r'/file/d/([^/]+)', url)
        if match:
            return f'https://lh3.googleusercontent.com/d/{match.group(1)}'
    if '1drv.ms/u/' in url:
        return url.replace('/u/', '/i/')
    if '1drv.ms/b/' in url:
        return url.replace('/b/', '/i/')
    return url


def _clean_hex(value):
    import re
    value = str(value or '').strip()
    return value.lower() if re.fullmatch(r'#[0-9a-fA-F]{6}', value) else None


def _clean_colors(raw):
    """Valida la lista de colores que manda el admin: [{'name': str, 'hex': '#rrggbb'}]."""
    import re
    if not isinstance(raw, list):
        return None
    out, seen = [], set()
    for c in raw[:30]:
        if not isinstance(c, dict):
            continue
        name = str(c.get('name') or '').strip()[:40]
        hexv = str(c.get('hex') or '').strip()
        if not name or name.lower() in seen:
            continue
        if not re.fullmatch(r'#[0-9a-fA-F]{6}', hexv):
            hexv = '#c8cbd6'
        seen.add(name.lower())
        out.append({'name': name, 'hex': hexv.lower()})
    return json.dumps(out, ensure_ascii=False) if out else None


@main.route('/manifest.webmanifest')
def web_manifest():
    """Permite "Agregar a pantalla de inicio" en el celular (catálogo, o el panel con ?app=panel)."""
    config = GlobalConfig.get_singleton()
    brand = (config.company_name if config and config.company_name else 'Impresión 3D')
    panel = request.args.get('app') == 'panel'
    data = {
        'name': f"{brand} · Panel" if panel else brand,
        'short_name': 'Panel' if panel else brand[:12],
        'start_url': url_for('main.dashboard') if panel else url_for('main.public_catalog'),
        'scope': '/',
        'display': 'standalone',
        'background_color': '#0b0d18',
        'theme_color': '#0b0d18',
        'lang': 'es-AR',
        'icons': [
            {'src': url_for('static', filename='img/icon-192.png'), 'sizes': '192x192', 'type': 'image/png'},
            {'src': url_for('static', filename='img/icon-512.png'), 'sizes': '512x512', 'type': 'image/png', 'purpose': 'any maskable'},
        ],
    }
    if panel:
        data['shortcuts'] = [
            {'name': 'Cargar producto', 'url': url_for('main.quick_add_product')},
            {'name': 'Pedidos web', 'url': url_for('main.customer_orders')},
        ]
    return Response(json.dumps(data, ensure_ascii=False), mimetype='application/manifest+json')


def _slugify(text):
    import re
    import unicodedata
    text = unicodedata.normalize('NFKD', text or '').encode('ascii', 'ignore').decode('ascii')
    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-') or 'producto'


def _absolute_url(url):
    """Las imágenes subidas al servidor son rutas relativas: para og:image hace falta la URL completa."""
    if url and url.startswith('/'):
        return request.url_root.rstrip('/') + url
    return url


def _catalog_product_payload(p, new_cutoff):
    """Datos de un producto tal como los usa el catálogo público (sin costos internos)."""
    images = []
    for img in sorted(p.images, key=lambda i: i.sort_order) if p.images else []:
        if img.image_url:
            images.append(_to_direct_image_url(img.image_url))
    if not images and p.image_url:
        images.append(_to_direct_image_url(p.image_url))
    # imagen principal primero, sin duplicados
    if p.image_url:
        main_img = _to_direct_image_url(p.image_url)
        images = [main_img] + [i for i in images if i != main_img]
    return {
        'id': p.id,
        'name': p.name,
        'slug': _slugify(p.name),
        'description': (p.description or '').strip(),
        'category': p.category or 'General',
        'price': p.public_price,
        'tiers': p.price_tiers(),
        'images': images,
        'thumbs': [_thumb_url(i) for i in images],
        'colors': p.colors,
        'video': p.video_url or '',
        'dimensions': p.dimensions or '',
        'is_new': bool(p.created_at and p.created_at >= new_cutoff),
        'url': url_for('main.public_product', product_id=p.id, slug=_slugify(p.name)),
    }


@main.route('/catalogo')
def public_catalog():
    """Catálogo público para clientes"""
    return _render_catalog()


@main.route('/catalogo/p/<int:product_id>')
@main.route('/catalogo/p/<int:product_id>-<slug>')
def public_product(product_id, slug=None):
    """Link propio de cada producto: comparte bien en WhatsApp/Instagram (vista previa con la
    foto del producto) y abre el catálogo con la ficha del producto ya desplegada."""
    product = Product.query.filter_by(id=product_id, visible=True).first()
    if not product:
        return redirect(url_for('main.public_catalog'))
    return _render_catalog(focus_product=product)


def _render_catalog(focus_product=None):
    config = GlobalConfig.get_singleton()
    products = (Product.query.filter_by(visible=True)
                .order_by(Product.created_at.desc(), Product.id.desc()).all())
    new_cutoff = datetime.utcnow() - timedelta(days=21)
    catalog = [_catalog_product_payload(p, new_cutoff) for p in products]
    # "Destacados": primero los que tienen foto (el catálogo se ve mucho mejor), después los nuevos
    catalog.sort(key=lambda item: 0 if item['images'] else 1)

    # Categorías con productos visibles, respetando el orden cargado en el admin
    counts = {}
    for item in catalog:
        counts[item['category']] = counts.get(item['category'], 0) + 1
    ordered = [c.name for c in Category.query.order_by(Category.id).all() if c.name in counts]
    ordered += sorted(c for c in counts if c not in ordered)
    categories = [{'name': c, 'count': counts[c]} for c in ordered]

    try:
        payment_methods = json.loads(config.payment_methods_json or '[]')
    except (ValueError, TypeError):
        payment_methods = []

    max_discount = max((t['discount'] for item in catalog for t in item['tiers']), default=0)
    hero_products = [item for item in catalog if item['images']][:3]

    focus = None
    og_image = None
    if focus_product:
        focus = next((item for item in catalog if item['id'] == focus_product.id), None)
        if focus and focus['images']:
            og_image = _absolute_url(focus['images'][0])
    if not og_image:
        if config and config.company_logo_url:
            og_image = _absolute_url(_to_direct_image_url(config.company_logo_url))
        elif hero_products:
            og_image = _absolute_url(hero_products[0]['images'][0])

    return render_template('public_catalog.html', config=config, catalog=catalog,
                           categories=categories, payment_methods=payment_methods,
                           max_discount=max_discount, hero_products=hero_products,
                           focus=focus, og_image=og_image)


@main.route('/robots.txt')
def robots_txt():
    """robots.txt básico: permite indexar el catálogo y la cotización, bloquea el panel admin."""
    lines = [
        "User-agent: *",
        "Allow: /catalogo",
        "Allow: /cotizar",
        "Disallow: /seguimiento/",
        "Disallow: /dashboard",
        "Disallow: /inventory",
        "Disallow: /sales",
        "Disallow: /config",
        "Disallow: /customer-orders",
        "Disallow: /cotizaciones",
        "Disallow: /reports",
        "Disallow: /users",
        "Disallow: /expenses",
        "Disallow: /categories",
        "Disallow: /cargar-producto",
        "Disallow: /api/",
        f"Sitemap: {url_for('main.sitemap_xml', _external=True)}",
    ]
    return Response("\n".join(lines), mimetype='text/plain')


@main.route('/sitemap.xml')
def sitemap_xml():
    """Sitemap dinámico con las páginas públicas del sitio."""
    pages = [
        {'loc': url_for('main.public_catalog', _external=True), 'priority': '1.0'},
        {'loc': url_for('main.quote_request_form', _external=True), 'priority': '0.8'},
    ]
    for p in Product.query.filter_by(visible=True).all():
        pages.append({'loc': url_for('main.public_product', product_id=p.id, slug=_slugify(p.name), _external=True), 'priority': '0.7'})
    xml = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for page in pages:
        xml.append(f"  <url><loc>{page['loc']}</loc><priority>{page['priority']}</priority></url>")
    xml.append('</urlset>')
    return Response("\n".join(xml), mimetype='application/xml')


@main.route('/seguimiento/<code>')
def track_order(code):
    """Página pública de seguimiento de un pedido del catálogo, por código único."""
    config = GlobalConfig.get_singleton()
    order = CustomerOrder.query.filter_by(tracking_code=code.strip().upper()).first()
    return render_template('track_order.html', order=order, config=config, steps=TRACKING_STEPS)


@main.route('/api/customer-orders/create', methods=['POST'])
@limiter.limit("8 per hour")
def api_customer_orders_create():
    """Crear orden de cliente desde el catálogo público"""
    try:
        data = request.get_json()

        # Honeypot anti-spam: campo oculto que sólo un bot completaría.
        # Respondemos como si todo saliera bien para no delatar el filtro.
        if data.get('website'):
            return jsonify({'success': True, 'order_id': 0, 'expires_at': None}), 201

        # Validar datos requeridos
        if not data.get('customer_name') or not data.get('customer_phone'):
            return jsonify({'error': 'Nombre y teléfono son requeridos'}), 400

        if not data.get('items') or len(data['items']) == 0:
            return jsonify({'error': 'La orden debe tener al menos un item'}), 400

        # Los precios se recalculan acá con los datos reales del producto: nunca se
        # confía en el precio/total que manda el navegador (se podría manipular).
        clean_items = []
        parsed = []
        for raw in data['items'][:50]:
            if not isinstance(raw, dict):
                continue
            try:
                product_id = int(raw.get('product_id'))
                quantity = max(1, min(int(raw.get('quantity', 1)), 9999))
            except (TypeError, ValueError):
                continue
            product = db.session.get(Product, product_id)
            if not product or not product.visible:
                continue
            parsed.append((product, quantity, raw))
        # El descuento por cantidad se calcula por producto sumando todos sus colores
        # (3 negros + 3 blancos = 6 unidades del mismo producto).
        qty_by_product = {}
        for product, quantity, _raw in parsed:
            qty_by_product[product.id] = qty_by_product.get(product.id, 0) + quantity
        for product, quantity, raw in parsed:
            line = {
                'product_id': product.id,
                'name': product.name,
                'quantity': quantity,
                'unit_price': product.unit_price_for_quantity(qty_by_product[product.id]),
            }
            # Color elegido: sólo se acepta si es uno de los que ofrece el producto
            wanted = str(raw.get('color') or '').strip().lower()
            match = next((c['name'] for c in product.colors if c['name'].lower() == wanted), None)
            if match:
                line['color'] = match
            clean_items.append(line)
        if not clean_items:
            return jsonify({'error': 'Los productos del carrito ya no están disponibles'}), 400
        total_amount = round(sum(i['quantity'] * i['unit_price'] for i in clean_items), 2)

        # Calcular fecha de expiración (48 horas)
        expires_at = datetime.utcnow() + timedelta(hours=48)

        # Crear orden de cliente
        customer_order = CustomerOrder(
            customer_name=str(data['customer_name']).strip()[:200],
            customer_phone=str(data['customer_phone']).strip()[:50],
            customer_email=(str(data.get('customer_email') or '').strip()[:120] or None),
            status='Pendiente',
            expires_at=expires_at,
            items_json=json.dumps(clean_items),
            total_amount=total_amount,
            notes=(str(data.get('notes') or '').strip()[:1000] or None),
            tracking_code=_generate_tracking_code(),
            tracking_status='Recibido'
        )

        db.session.add(customer_order)
        db.session.commit()

        # Avisar por Telegram (si está configurado). Nunca debe romper la
        # creación del pedido si falla el envío.
        notify_new_customer_order(customer_order)

        return jsonify({
            'success': True,
            'order_id': customer_order.id,
            'expires_at': expires_at.isoformat(),
            'tracking_code': customer_order.tracking_code,
            'tracking_url': url_for('main.track_order', code=customer_order.tracking_code, _external=True),
            'total_amount': total_amount,
            'items': clean_items
        }), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


@main.route('/api/customer-orders')
@login_required
def api_customer_orders_list():
    """Listar órdenes de clientes"""
    orders = CustomerOrder.query.order_by(CustomerOrder.created_at.desc()).all()
    return jsonify([{
        'id': o.id,
        'customer_name': o.customer_name,
        'customer_phone': o.customer_phone,
        'customer_email': o.customer_email,
        'status': o.status,
        'created_at': o.created_at.isoformat(),
        'expires_at': o.expires_at.isoformat() if o.expires_at else None,
        'is_expired': o.is_expired,
        'items': o.items,
        'total_amount': o.total_amount,
        'tracking_code': o.tracking_code,
        'tracking_status': o.tracking_status,
        'notes': o.notes
    } for o in orders])


# ==================== QUOTE REQUESTS (Cotizaciones a medida) ====================

@main.route('/cotizar')
def quote_request_form():
    """Formulario público para pedir cotización de una pieza que no está en el catálogo."""
    config = GlobalConfig.get_singleton()
    return render_template('quote_request.html', config=config)


@main.route('/api/quote-requests/create', methods=['POST'])
@limiter.limit("6 per hour")
def api_quote_requests_create():
    """Crear una solicitud de cotización a medida (con archivo opcional)."""
    try:
        # Honeypot anti-spam
        if request.form.get('website'):
            return jsonify({'success': True, 'quote_id': 0}), 201

        customer_name = (request.form.get('customer_name') or '').strip()
        customer_phone = (request.form.get('customer_phone') or '').strip()
        customer_email = (request.form.get('customer_email') or '').strip() or None
        description = (request.form.get('description') or '').strip()
        reference_link = (request.form.get('reference_link') or '').strip() or None
        try:
            quantity = max(1, int(request.form.get('quantity', 1)))
        except (TypeError, ValueError):
            quantity = 1

        if not customer_name or not customer_phone:
            return jsonify({'error': 'Nombre y teléfono son requeridos'}), 400
        if not description:
            return jsonify({'error': 'Contanos qué pieza necesitás'}), 400

        stored_filename = None
        original_filename = None
        uploaded_file = request.files.get('file')
        if uploaded_file and uploaded_file.filename:
            original_filename = uploaded_file.filename
            ext = os.path.splitext(original_filename)[1].lower()
            if ext not in ALLOWED_QUOTE_EXTENSIONS:
                return jsonify({'error': f'Formato de archivo no permitido ({ext or "?"}). Se acepta: ' + ', '.join(sorted(ALLOWED_QUOTE_EXTENSIONS))}), 400

            uploaded_file.seek(0, os.SEEK_END)
            size = uploaded_file.tell()
            uploaded_file.seek(0)
            if size > MAX_QUOTE_FILE_SIZE:
                return jsonify({'error': f'El archivo supera el tamaño máximo permitido ({MAX_QUOTE_FILE_SIZE // (1024*1024)}MB)'}), 400

            stored_filename = f"{uuid.uuid4().hex}{ext}"
            uploaded_file.save(os.path.join(_quote_upload_dir(), stored_filename))

        quote = QuoteRequest(
            customer_name=customer_name,
            customer_phone=customer_phone,
            customer_email=customer_email,
            description=description,
            quantity=quantity,
            reference_link=reference_link,
            file_path=stored_filename,
            original_filename=original_filename,
            status='Nueva'
        )
        db.session.add(quote)
        db.session.commit()

        notify_new_quote_request(quote)

        return jsonify({'success': True, 'quote_id': quote.id}), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


@main.route('/cotizaciones')
@login_required
def quote_requests_page():
    """Panel admin: listado de solicitudes de cotización a medida."""
    quotes = QuoteRequest.query.order_by(QuoteRequest.created_at.desc()).all()
    return render_template('quote_requests.html', quotes=quotes)


@main.route('/api/quote-requests/<int:quote_id>/status', methods=['POST'])
@login_required
def api_quote_request_update_status(quote_id):
    """Actualizar el estado de una cotización (Nueva, Cotizada, Rechazada)."""
    try:
        quote = QuoteRequest.query.get_or_404(quote_id)
        data = request.get_json() or {}
        new_status = data.get('status')
        if new_status not in ('Nueva', 'Cotizada', 'Rechazada'):
            return jsonify({'error': 'Estado inválido'}), 400
        quote.status = new_status
        db.session.commit()
        return jsonify({'success': True})
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


@main.route('/api/quote-requests/<int:quote_id>/file')
@login_required
def api_quote_request_file(quote_id):
    """Descargar el archivo adjunto de una solicitud de cotización."""
    quote = QuoteRequest.query.get_or_404(quote_id)
    if not quote.file_path:
        return jsonify({'error': 'Esta cotización no tiene archivo adjunto'}), 404
    return send_from_directory(_quote_upload_dir(), quote.file_path, as_attachment=True,
                                download_name=quote.original_filename or quote.file_path)


@main.route('/api/quote-requests/<int:quote_id>', methods=['DELETE'])
@login_required
def api_quote_request_delete(quote_id):
    """Eliminar una solicitud de cotización (y su archivo, si tenía)."""
    try:
        quote = QuoteRequest.query.get_or_404(quote_id)
        if quote.file_path:
            file_full_path = os.path.join(_quote_upload_dir(), quote.file_path)
            if os.path.exists(file_full_path):
                os.remove(file_full_path)
        db.session.delete(quote)
        db.session.commit()
        return jsonify({'success': True})
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


# ==================== LOGIN / AUTHENTICATION ====================

@main.route('/login', methods=['GET', 'POST'])
@limiter.limit("15 per 5 minutes", methods=['POST'])
def login():
    """Página de login"""
    if current_user.is_authenticated:
        return redirect(url_for('main.dashboard'))
    if request.method == 'POST':
        username = (request.form.get('username') or '').strip()
        password = request.form.get('password') or ''

        user = User.query.filter_by(username=username).first()
        if user and user.check_password(password):
            login_user(user, remember=bool(request.form.get('remember')))
            # Volver a la página que pidió login (sólo rutas internas, nunca a otro dominio)
            next_url = request.args.get('next') or ''
            if next_url.startswith('/') and not next_url.startswith('//'):
                return redirect(next_url)
            return redirect(url_for('main.dashboard'))
        else:
            flash('Usuario o contraseña incorrectos', 'error')
    
    return render_template('login.html')


@main.route('/logout')
@login_required
def logout():
    """Cerrar sesión"""
    logout_user()
    return redirect(url_for('main.login'))


@main.route('/setup', methods=['GET', 'POST'])
@limiter.limit("10 per hour", methods=['POST'])
def setup():
    """Primer arranque: si todavía no hay usuarios, permite crear el administrador eligiendo
    usuario y contraseña. (Antes se creaba solo con contraseña "1234", y cualquiera que entrara
    primero a la web podía usarla.)"""
    if User.query.count() > 0:
        return redirect(url_for('main.login'))
    error = None
    if request.method == 'POST':
        username = (request.form.get('username') or '').strip()[:80]
        password = request.form.get('password') or ''
        if not username:
            error = 'Elegí un nombre de usuario.'
        elif len(password) < 6:
            error = 'La contraseña tiene que tener al menos 6 caracteres.'
        elif password != request.form.get('password2'):
            error = 'Las contraseñas no coinciden.'
        else:
            user = User(username=username, role='admin')
            user.set_password(password)
            db.session.add(user)
            db.session.commit()
            login_user(user, remember=True)
            flash('¡Listo! Tu usuario administrador quedó creado.', 'success')
            return redirect(url_for('main.config_page'))
    return render_template('setup.html', error=error)


# ==================== REPORTS ====================

@main.route('/reports')
@login_required
def reports():
    """Página de reportes"""
    return render_template('reports.html')


@main.route('/api/reports')
@login_required
def api_reports():
    """API para obtener datos de reportes"""
    return jsonify(_build_report(request.args))


def _build_report(args):
    """Calcula el reporte de ventas para el período pedido (lo usan la API y la exportación)."""
    report_type = args.get('type', 'monthly')
    try:
        period_offset = int(args.get('offset', 0))
    except (TypeError, ValueError):
        period_offset = 0
    specific_date = args.get('date')

    now = datetime.utcnow()
    if specific_date:
        try:
            now = datetime.strptime(specific_date, '%Y-%m-%d')
        except ValueError:
            pass
    now = datetime(now.year, now.month, now.day)
    
    # Calculate date range based on report type and offset
    if report_type == 'daily':
        start_date = now - timedelta(days=period_offset)
        end_date = start_date + timedelta(days=1)
    elif report_type == 'weekly':
        start_date = now - timedelta(weeks=period_offset)
        start_date = start_date - timedelta(days=start_date.weekday())  # Start of week (Monday)
        end_date = start_date + timedelta(weeks=1)
    else:  # monthly (aritmética de meses exacta: "3 anteriores" = 3 meses calendario atrás)
        month_index = now.year * 12 + (now.month - 1) - period_offset
        start_date = datetime(month_index // 12, month_index % 12 + 1, 1)
        if start_date.month == 12:
            end_date = datetime(start_date.year + 1, 1, 1)
        else:
            end_date = datetime(start_date.year, start_date.month + 1, 1)
    
    # Query orders in the date range
    orders = Order.query.filter(
        Order.date >= start_date,
        Order.date < end_date,
        Order.status != 'Cancelled'
    ).all()
    
    # Calculate totals
    total_revenue = sum(o.total_amount_billed or 0 for o in orders)
    total_orders = len(orders)
    total_products = sum(item.quantity for o in orders for item in o.items)
    total_profit = sum(
        sum((item.unit_price_sold - item.unit_production_cost_snapshot) * item.quantity for item in o.items)
        for o in orders
    )
    
    # Revenue by day
    revenue_by_day = {}
    for order in orders:
        day_key = order.date.strftime('%Y-%m-%d')
        revenue_by_day[day_key] = revenue_by_day.get(day_key, 0) + (order.total_amount_billed or 0)
    
    # Top products
    product_counts = {}
    for order in orders:
        for item in order.items:
            product_name = item.product.name if item.product else 'Unknown'
            product_counts[product_name] = product_counts.get(product_name, 0) + item.quantity
    
    top_products = sorted(product_counts.items(), key=lambda x: x[1], reverse=True)[:10]
    
    # Prepare orders data for table
    orders_data = []
    for order in sorted(orders, key=lambda o: o.date, reverse=True):
        products_list = ', '.join([item.product.name if item.product else 'Unknown' for item in order.items])
        quantity = sum(item.quantity for item in order.items)
        orders_data.append({
            'id': order.id,
            'date': order.date.isoformat(),
            'customer_name': order.customer.full_name if order.customer else '-',
            'products': products_list,
            'quantity': quantity,
            'total': order.total_amount_billed or 0,
            'status': order.status
        })
    
    return {
        'start': start_date.strftime('%Y-%m-%d'),
        'end': (end_date - timedelta(days=1)).strftime('%Y-%m-%d'),
        'total_revenue': total_revenue,
        'total_orders': total_orders,
        'total_products': total_products,
        'total_profit': total_profit,
        'revenue_by_day': {
            'labels': sorted(revenue_by_day.keys()),
            'data': [revenue_by_day[k] for k in sorted(revenue_by_day.keys())]
        },
        'top_products': {
            'labels': [p[0] for p in top_products],
            'data': [p[1] for p in top_products]
        },
        'orders': orders_data
    }


@main.route('/api/reports/export')
@login_required
def api_reports_export():
    """Descarga el reporte del período como CSV (se abre directo en Excel / Google Sheets)."""
    import csv
    import io
    data = _build_report(request.args)
    out = io.StringIO()
    out.write('\ufeff')  # BOM: Excel reconoce los acentos
    w = csv.writer(out, delimiter=';')
    w.writerow(['Reporte de ventas', f"{data['start']} al {data['end']}"])
    w.writerow(['Ingresos', f"{data['total_revenue']:.2f}".replace('.', ',')])
    w.writerow(['Ganancia estimada', f"{data['total_profit']:.2f}".replace('.', ',')])
    w.writerow(['Ventas', data['total_orders']])
    w.writerow(['Unidades vendidas', data['total_products']])
    w.writerow([])
    w.writerow(['#', 'Fecha', 'Cliente', 'Productos', 'Unidades', 'Total', 'Estado'])
    for o in data['orders']:
        w.writerow([o['id'], o['date'][:10], o['customer_name'], o['products'], o['quantity'],
                    f"{o['total']:.2f}".replace('.', ','), o['status']])
    filename = f"reporte_{data['start']}_{data['end']}.csv"
    return Response(out.getvalue(), mimetype='text/csv; charset=utf-8',
                    headers={'Content-Disposition': f'attachment; filename="{filename}"'})
