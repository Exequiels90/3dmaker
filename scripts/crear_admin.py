"""Crea un usuario administrador o le cambia la contraseña a uno existente.

Uso (desde la carpeta del proyecto, en la consola de PythonAnywhere o en tu PC):
    python3 scripts/crear_admin.py

Te pide usuario y contraseña (la contraseña no se muestra mientras la escribís).
Sirve también si te olvidaste la contraseña del panel.
"""
import getpass
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

from app import create_app  # noqa: E402
from models import db, User  # noqa: E402

app = create_app()
with app.app_context():
    username = input("Usuario [admin]: ").strip() or "admin"
    while True:
        password = getpass.getpass("Contraseña nueva (mínimo 6 caracteres): ")
        if len(password) < 6:
            print("  Muy corta, probá de nuevo.")
            continue
        if getpass.getpass("Repetila: ") != password:
            print("  No coinciden, probá de nuevo.")
            continue
        break

    user = User.query.filter_by(username=username).first()
    if user:
        user.set_password(password)
        user.role = 'admin'
        print(f"✓ Contraseña actualizada para '{username}' (rol: admin).")
    else:
        user = User(username=username, role='admin')
        user.set_password(password)
        db.session.add(user)
        print(f"✓ Usuario administrador '{username}' creado.")
    db.session.commit()
