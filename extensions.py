"""Extensiones compartidas entre app.py y routes.py (evita imports circulares)."""
from flask import request
from flask_limiter import Limiter


def client_ip():
    """IP real del visitante.

    En PythonAnywhere todas las requests llegan desde el balanceador de carga, así que
    request.remote_addr es SIEMPRE la misma IP interna: si se usara eso, el límite de
    "8 pedidos por hora" sería para todo el sitio junto y no por persona.
    El balanceador pone la IP real en el header X-Real-IP.
    """
    real_ip = request.headers.get('X-Real-IP', '').strip()
    if real_ip:
        return real_ip
    forwarded = request.headers.get('X-Forwarded-For', '')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.remote_addr or '127.0.0.1'


# Límites por defecto generosos; los endpoints públicos sensibles a spam
# (crear pedido, crear cotización, login) tienen límites más estrictos
# aplicados directamente sobre esas rutas.
limiter = Limiter(key_func=client_ip, default_limits=[], storage_uri="memory://")
