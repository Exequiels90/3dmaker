"""Optimiza las fotos de productos que ya estaban subidas al servidor.

Uso (en la consola de PythonAnywhere, desde la carpeta del proyecto):
    python3 scripts/optimizar_imagenes.py

- Re-comprime las fotos pesadas manteniendo el MISMO nombre (no se rompe ningún link).
- Crea las miniaturas que usa el catálogo.
Se puede correr las veces que quieras: lo que ya está optimizado no se toca.
"""
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from images import optimize_existing, PIL_AVAILABLE  # noqa: E402

if not PIL_AVAILABLE:
    print("Falta Pillow. Instalalo con: pip3 install --user Pillow")
    sys.exit(1)

folder = os.path.join(BASE, 'static', 'uploads', 'products')
print(f"Revisando {folder} ...")
optimized, thumbs, saved = optimize_existing(folder)
print(f"\nListo: {optimized} fotos re-comprimidas ({saved / 1024 / 1024:.1f} MB ahorrados), {thumbs} miniaturas creadas.")
