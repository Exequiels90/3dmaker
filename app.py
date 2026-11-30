from flask import Flask, session, request, g
from flask_login import LoginManager
from flask_babel import Babel, gettext
from models import db, GlobalConfig, User
from routes import main as main_blueprint
from extensions import limiter
import os
import time
import sqlite3
from datetime import datetime


def _daily_backup(db_path, basedir, keep=7):
    """Copia de seguridad local de la base, una por día, antes de tocar su estructura.
    Se guardan las últimas `keep` copias en instance/backups/."""
    if not os.path.exists(db_path):
        return
    try:
        backup_dir = os.path.join(basedir, 'instance', 'backups')
        os.makedirs(backup_dir, exist_ok=True)
        target = os.path.join(backup_dir, f"so-{datetime.now().strftime('%Y%m%d')}.sqlite")
        if not os.path.exists(target):
            # API de backup de sqlite: copia consistente aunque la base esté en uso
            src = sqlite3.connect(db_path)
            dst = sqlite3.connect(target)
            with dst:
                src.backup(dst)
            src.close()
            dst.close()
        backups = sorted(f for f in os.listdir(backup_dir) if f.startswith('so-') and f.endswith('.sqlite'))
        for old in backups[:-keep]:
            os.remove(os.path.join(backup_dir, old))
    except Exception as e:
        print(f"⚠️ No se pudo hacer la copia diaria de la base: {e}")


def _add_missing_model_columns():
    """Compara cada modelo con la tabla real y agrega las columnas que falten (sin borrar nada).
    Así, cuando se suma un campo nuevo a models.py, la base existente se actualiza sola
    y nunca aparece el error "no such column"."""
    from sqlalchemy import inspect, text
    inspector = inspect(db.engine)
    existing_tables = set(inspector.get_table_names())
    with db.engine.begin() as conn:
        for table in db.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue
            present = {c['name'] for c in inspector.get_columns(table.name)}
            for col in table.columns:
                if col.name in present or col.primary_key:
                    continue
                col_type = col.type.compile(dialect=db.engine.dialect)
                default_sql = ''
                default = getattr(col.default, 'arg', None) if col.default is not None else None
                if isinstance(default, bool):
                    default_sql = f" DEFAULT {1 if default else 0}"
                elif isinstance(default, (int, float)):
                    default_sql = f" DEFAULT {default}"
                elif isinstance(default, str):
                    default_sql = " DEFAULT '" + default.replace("'", "''") + "'"
                try:
                    conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {col_type}{default_sql}'))
                    print(f"✓ Columna agregada: {table.name}.{col.name}")
                except Exception as e:
                    print(f"⚠️ No se pudo agregar {table.name}.{col.name}: {e}")


def _ensure_new_columns(db_path):
    """Migración liviana y no destructiva: agrega columnas nuevas a tablas
    existentes sin borrar datos. Se ejecuta en cada arranque; si la columna
    ya existe, no hace nada. Si la base de datos todavía no existe,
    db.create_all() la va a crear completa (con estas columnas incluidas)."""
    if not os.path.exists(db_path):
        return

    # tabla -> [(columna, definición SQL)]
    required_columns = {
        'global_config': [
            ('telegram_bot_token', 'VARCHAR(200)'),
            ('telegram_chat_id', 'VARCHAR(100)'),
            ('telegram_notify_enabled', 'BOOLEAN DEFAULT 0'),
            ('backup_email_to', 'VARCHAR(200)'),
            ('backup_smtp_user', 'VARCHAR(200)'),
            ('backup_smtp_password', 'VARCHAR(200)'),
            ('backup_enabled', 'BOOLEAN DEFAULT 0'),
            ('backup_last_sent_at', 'DATETIME'),
            ('customer_email_enabled', 'BOOLEAN DEFAULT 0'),
        ],
        'product': [
            ('video_url', 'VARCHAR(500)'),
            ('colors_json', 'TEXT'),
            ('dimensions', 'VARCHAR(120)'),
        ],
        'customer_order': [
            ('tracking_code', 'VARCHAR(20)'),
            ("tracking_status", "VARCHAR(30) DEFAULT 'Recibido'"),
            ('notes', 'TEXT'),
        ],
    }

    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        for table, columns in required_columns.items():
            cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
            )
            if not cursor.fetchone():
                continue  # La tabla se creará desde cero con create_all()

            cursor.execute(f"PRAGMA table_info({table})")
            existing = {row[1] for row in cursor.fetchall()}

            for col_name, col_def in columns:
                if col_name not in existing:
                    try:
                        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")
                        print(f"✓ Columna agregada: {table}.{col_name}")
                    except Exception as col_err:
                        print(f"⚠️ No se pudo agregar {table}.{col_name}: {col_err}")

        # Backfill: asignar tracking_code a pedidos de catálogo que todavía no tengan uno
        # (pedidos creados antes de que existiera esta funcionalidad).
        try:
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='customer_order'")
            if cursor.fetchone():
                cursor.execute("SELECT id FROM customer_order WHERE tracking_code IS NULL OR tracking_code = ''")
                rows_missing_code = cursor.fetchall()
                if rows_missing_code:
                    import uuid
                    cursor.execute("SELECT tracking_code FROM customer_order WHERE tracking_code IS NOT NULL")
                    used_codes = {r[0] for r in cursor.fetchall()}
                    for (order_id,) in rows_missing_code:
                        code = uuid.uuid4().hex[:10].upper()
                        while code in used_codes:
                            code = uuid.uuid4().hex[:10].upper()
                        used_codes.add(code)
                        cursor.execute("UPDATE customer_order SET tracking_code = ? WHERE id = ?", (code, order_id))
                    print(f"✓ tracking_code asignado a {len(rows_missing_code)} pedido(s) existentes")
        except Exception as backfill_err:
            print(f"⚠️ No se pudo hacer backfill de tracking_code: {backfill_err}")

        conn.commit()
        conn.close()
    except Exception as e:
        print(f"⚠️ Migración liviana omitida: {e}")


def _load_secret_key(basedir):
    """Clave para firmar sesiones. Prioridad: variable de entorno SECRET_KEY;
    si no existe, se genera una vez y se guarda en instance/secret_key (fuera del repo),
    así las sesiones sobreviven a reinicios y nadie puede falsificar cookies con
    una clave conocida."""
    env_key = os.environ.get('SECRET_KEY')
    if env_key:
        return env_key
    instance_dir = os.path.join(basedir, 'instance')
    key_path = os.path.join(instance_dir, 'secret_key')
    try:
        if os.path.exists(key_path):
            with open(key_path) as f:
                key = f.read().strip()
                if key:
                    return key
        os.makedirs(instance_dir, exist_ok=True)
        import secrets
        key = secrets.token_hex(32)
        with open(key_path, 'w') as f:
            f.write(key)
        return key
    except OSError:
        import secrets
        return secrets.token_hex(32)


# Endpoints públicos que reciben datos de visitantes sin sesión (catálogo / cotizar).
# No usan la sesión para nada, así que el CSRF no aplica; tienen límite de envíos.
CSRF_EXEMPT_PATHS = {'/api/customer-orders/create', '/api/quote-requests/create'}


def _install_security(app):
    """Protección CSRF (token por sesión) + respuestas claras cuando se supera un límite."""
    @app.after_request
    def _retry_pending_telegram(response):
        # Reintenta avisos de Telegram que fallaron por el proxy (máx. 1 vez por minuto)
        if not request.path.startswith('/static/'):
            try:
                from routes import flush_telegram_queue
                flush_telegram_queue()
            except Exception:
                pass
        return response

    import hmac
    import secrets
    from flask import jsonify, flash, redirect, render_template_string

    app.config.setdefault('CSRF_ENABLED', True)

    def get_csrf_token():
        token = session.get('_csrf_token')
        if not token:
            token = secrets.token_urlsafe(32)
            session['_csrf_token'] = token
        return token

    @app.context_processor
    def inject_csrf():
        return dict(csrf_token=get_csrf_token)

    @app.before_request
    def csrf_protect():
        if not app.config.get('CSRF_ENABLED', True):
            return
        if request.method in ('GET', 'HEAD', 'OPTIONS', 'TRACE') or request.path in CSRF_EXEMPT_PATHS:
            return
        sent = request.headers.get('X-CSRFToken') or request.form.get('csrf_token') or ''
        expected = session.get('_csrf_token') or ''
        if expected and sent and hmac.compare_digest(sent, expected):
            return
        if request.path.startswith('/api/') or request.is_json:
            return jsonify({'error': 'La sesión se venció o la página quedó abierta mucho tiempo. Recargá la página e intentá de nuevo.'}), 400
        flash('La página estuvo abierta mucho tiempo. Probá de nuevo.', 'warning')
        return redirect(request.full_path if request.query_string else request.path)

    def _error_page(code, title, message):
        from flask import render_template
        if request.path.startswith('/api/'):
            return jsonify({'error': title}), code
        try:
            from models import GlobalConfig
            cfg = GlobalConfig.get_singleton()
        except Exception:
            cfg = None
        return render_template('error.html', code=code, title=title, message=message, config=cfg), code

    @app.errorhandler(404)
    def not_found(e):
        return _error_page(404, gettext('No encontramos esta página'),
                           gettext('Puede que el link esté mal escrito o que el producto ya no esté disponible.'))

    @app.errorhandler(500)
    def server_error(e):
        try:
            from models import db
            db.session.rollback()
        except Exception:
            pass
        return _error_page(500, gettext('Algo salió mal de nuestro lado'),
                           gettext('Ya quedó registrado. Probá de nuevo en un rato o escribinos si sigue pasando.'))

    @app.errorhandler(429)
    def too_many_requests(e):
        msg = 'Hiciste demasiados intentos seguidos. Esperá unos minutos y probá de nuevo.'
        if request.path.startswith('/api/') or request.is_json:
            return jsonify({'error': msg}), 429
        if request.path.startswith('/login'):
            flash(msg, 'error')
            return redirect(request.path), 303
        return render_template_string('<p style="font-family:sans-serif;padding:40px">{{ m }}</p>', m=msg), 429


def get_locale():
    """Obtener el idioma preferido del usuario"""
    # 1. Verificar si el usuario seleccionó un idioma en la sesión
    if 'language' in session:
        return session['language']
    # 2. Verificar el idioma del navegador
    return request.accept_languages.best_match(['es', 'en']) or 'es'


def create_app(database_path=None):
    app = Flask(__name__)
    # Detrás del proxy de PythonAnywhere: respetar https:// en los links absolutos
    # (QR, vista previa al compartir, link de seguimiento, emails). Si el header no
    # viene (por ejemplo corriendo en tu PC), no cambia nada.
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)
    basedir = os.path.abspath(os.path.dirname(__file__))
    db_path = database_path or os.path.join(basedir, 'so.sqlite')
    
    # Copia diaria ANTES de cualquier cambio (incluido FORCE_RESET_DB)
    _daily_backup(db_path, basedir)

    # Borrado explícito sólo si se define FORCE_RESET_DB=true (queda la copia de arriba)
    force_delete_db = os.environ.get('FORCE_RESET_DB', 'false').lower() == 'true'
    if os.path.exists(db_path) and force_delete_db:
        try:
            os.remove(db_path)
            print(f"✓ Deleted old database: {db_path}")
            time.sleep(0.5)  # Brief pause to ensure file is released
        except Exception as e:
            print(f"⚠️ Could not delete database: {e}")
    
    # Migración liviana no destructiva (agrega columnas nuevas si faltan)
    _ensure_new_columns(db_path)

    app.config['SQLALCHEMY_DATABASE_URI'] = f'sqlite:///{db_path}'
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    app.secret_key = _load_secret_key(basedir)
    app.config['SESSION_COOKIE_HTTPONLY'] = True
    app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    app.config['MAX_CONTENT_LENGTH'] = 25 * 1024 * 1024  # tope de subida (imágenes/archivos de cotización)
    
    # Configurar Flask-Babel
    app.config['BABEL_DEFAULT_LOCALE'] = 'es'
    app.config['BABEL_SUPPORTED_LOCALES'] = ['es', 'en']
    app.config['BABEL_TRANSLATION_DIRECTORIES'] = 'translations'
    babel = Babel(app)
    babel.init_app(app, locale_selector=get_locale)
    
    # Agregar función de traducción al contexto global
    @app.context_processor
    def inject_babel():
        return dict(_=gettext)

    # Agregar configuración global al contexto
    @app.context_processor
    def inject_config():
        try:
            config = GlobalConfig.get_singleton()
            return dict(config=config)
        except:
            return dict(config=None)

    # Idioma activo ('es' / 'en') para las plantillas y el JavaScript
    @app.context_processor
    def inject_lang():
        try:
            return dict(current_lang=str(get_locale() or 'es')[:2])
        except Exception:
            return dict(current_lang='es')

    # Contadores del menú lateral (pedidos web pendientes y cotizaciones nuevas)
    @app.context_processor
    def inject_nav_counts():
        try:
            from flask_login import current_user
            if not current_user.is_authenticated:
                return dict(nav_counts=None)
            from models import CustomerOrder, QuoteRequest
            return dict(nav_counts={
                'orders': CustomerOrder.query.filter_by(status='Pendiente').count(),
                'quotes': QuoteRequest.query.filter_by(status='Nueva').count(),
            })
        except Exception:
            return dict(nav_counts=None)

    # Formato de dinero estilo argentino: $ 14.900 / $ 1.250,50
    @app.template_filter('money')
    def money_filter(value):
        try:
            value = float(value or 0)
        except (TypeError, ValueError):
            return '$ 0'
        if abs(value - round(value)) < 0.005:
            txt = f"{round(value):,.0f}".replace(',', '.')
        else:
            txt = f"{value:,.2f}".replace(',', 'X').replace('.', ',').replace('X', '.')
        return f"$ {txt}"

    # Agregar el año actual al contexto (para el footer del catálogo, etc.)
    @app.context_processor
    def inject_current_year():
        return dict(current_year=datetime.utcnow().year)

    # Configure Flask-Login
    login_manager = LoginManager()
    login_manager.init_app(app)
    login_manager.login_view = 'main.login'
    login_manager.login_message = 'Por favor iniciá sesión para acceder.'
    login_manager.login_message_category = 'info'

    @login_manager.unauthorized_handler
    def unauthorized():
        # Las APIs responden JSON 401 (no una página HTML de login)
        from flask import jsonify, redirect, url_for, flash
        if request.path.startswith('/api/'):
            return jsonify({'error': 'Sesión expirada. Volvé a iniciar sesión.'}), 401
        flash(login_manager.login_message, login_manager.login_message_category)
        return redirect(url_for('main.login', next=request.full_path if request.query_string else request.path))
    
    @login_manager.user_loader
    def load_user(user_id):
        return db.session.get(User, int(user_id))

    db.init_app(app)
    limiter.init_app(app)
    app.register_blueprint(main_blueprint)
    _install_security(app)

    with app.app_context():
        try:
            db.create_all()
            _add_missing_model_columns()
            # Ensure GlobalConfig singleton exists
            GlobalConfig.get_singleton()
        except Exception as e:
            # IMPORTANTE: nunca borrar la base automáticamente. Antes, ante un error de
            # estructura, se eliminaba so.sqlite y se perdían todas las ventas/productos.
            # Ahora se informa el error; hay una copia diaria en instance/backups/.
            db.session.rollback()
            print(f"❌ Error al inicializar la base de datos: {e}")
            print("   No se borró nada. Hay copias de seguridad en instance/backups/.")
            raise

    return app


if __name__ == '__main__':
    app = create_app()
    app.run(debug=True, port=5000)
