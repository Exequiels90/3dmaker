"""Optimización de imágenes de producto.

- Al subir: corrige la orientación (fotos de celular), achica a un máximo razonable
  y comprime. Una foto de celular de 4-6 MB queda en ~200-400 KB sin pérdida visible.
- Genera una miniatura liviana (thumbs/) que usan las tarjetas del catálogo.
- Si Pillow no está instalado, todo sigue funcionando: se guarda el archivo original.
"""
import os
import uuid

try:
    from PIL import Image, ImageOps
    PIL_AVAILABLE = True
except ImportError:  # pragma: no cover
    PIL_AVAILABLE = False

MAX_SIDE = 1600        # px, imagen principal (ficha de producto / zoom)
THUMB_SIDE = 720       # px, tarjetas del catálogo (se ven a ~300 px, x2 para pantallas retina)
JPEG_QUALITY = 84
THUMB_QUALITY = 78
THUMBS_DIRNAME = 'thumbs'


def _has_alpha(img):
    return img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info)


def _prepare(img):
    """Corrige orientación EXIF y normaliza el modo de color."""
    img = ImageOps.exif_transpose(img)
    if _has_alpha(img):
        return img.convert('RGBA')
    return img.convert('RGB')


def _save(img, path, quality):
    if img.mode == 'RGBA':
        img.save(path, 'PNG', optimize=True)
    else:
        img.save(path, 'JPEG', quality=quality, optimize=True, progressive=True)


def thumb_path_for(upload_dir, filename):
    base = os.path.splitext(filename)[0]
    return os.path.join(upload_dir, THUMBS_DIRNAME, base + '.jpg')


def make_thumbnail(source_path, upload_dir, filename):
    """Crea/actualiza la miniatura de un archivo ya guardado. Devuelve True si la creó."""
    if not PIL_AVAILABLE:
        return False
    try:
        with Image.open(source_path) as im:
            if getattr(im, 'is_animated', False):
                return False  # los GIF animados se muestran tal cual
            img = _prepare(im)
            img.thumbnail((THUMB_SIDE, THUMB_SIDE * 1.25), Image.LANCZOS)
            if img.mode == 'RGBA':
                bg = Image.new('RGB', img.size, (236, 238, 243))
                bg.paste(img, mask=img.split()[-1])
                img = bg
            os.makedirs(os.path.join(upload_dir, THUMBS_DIRNAME), exist_ok=True)
            img.save(thumb_path_for(upload_dir, filename), 'JPEG', quality=THUMB_QUALITY, optimize=True, progressive=True)
            return True
    except Exception as e:
        print(f"⚠️ No se pudo crear la miniatura de {filename}: {e}")
        return False


def save_product_image(file_storage, upload_dir, ext):
    """Guarda una imagen subida optimizada. Devuelve el nombre de archivo final."""
    os.makedirs(upload_dir, exist_ok=True)
    name = uuid.uuid4().hex
    if not PIL_AVAILABLE or ext == '.gif':
        filename = name + ext
        file_storage.save(os.path.join(upload_dir, filename))
        make_thumbnail(os.path.join(upload_dir, filename), upload_dir, filename)
        return filename
    try:
        with Image.open(file_storage.stream) as im:
            img = _prepare(im)
            img.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
            filename = name + ('.png' if img.mode == 'RGBA' else '.jpg')
            path = os.path.join(upload_dir, filename)
            _save(img, path, JPEG_QUALITY)
    except Exception as e:
        # Archivo raro que Pillow no entiende: se guarda como vino
        print(f"⚠️ No se pudo optimizar la imagen ({e}); se guarda el original")
        file_storage.stream.seek(0)
        filename = name + ext
        path = os.path.join(upload_dir, filename)
        file_storage.save(path)
    make_thumbnail(path, upload_dir, filename)
    return filename


def optimize_existing(upload_dir, min_bytes=500 * 1024, verbose=True):
    """Para fotos que ya estaban subidas: re-comprime las pesadas (mismo nombre, así no se
    rompe ningún link) y genera las miniaturas que falten. Devuelve (optimizadas, miniaturas, ahorro_bytes)."""
    if not PIL_AVAILABLE or not os.path.isdir(upload_dir):
        return 0, 0, 0
    optimized = thumbs = saved = 0
    for filename in sorted(os.listdir(upload_dir)):
        path = os.path.join(upload_dir, filename)
        ext = os.path.splitext(filename)[1].lower()
        if not os.path.isfile(path) or ext not in ('.jpg', '.jpeg', '.png', '.webp', '.gif'):
            continue
        before = os.path.getsize(path)
        if ext in ('.jpg', '.jpeg', '.webp') and before > min_bytes:
            try:
                with Image.open(path) as im:
                    img = _prepare(im)
                    img.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
                    tmp = path + '.tmp'
                    if ext == '.webp':
                        img.save(tmp, 'WEBP', quality=JPEG_QUALITY)
                    else:
                        img.convert('RGB').save(tmp, 'JPEG', quality=JPEG_QUALITY, optimize=True, progressive=True)
                if os.path.getsize(tmp) < before:
                    os.replace(tmp, path)
                    optimized += 1
                    saved += before - os.path.getsize(path)
                    if verbose:
                        print(f"  ✓ {filename}: {before // 1024} KB → {os.path.getsize(path) // 1024} KB")
                else:
                    os.remove(tmp)
            except Exception as e:
                print(f"  ⚠️ {filename}: {e}")
        if not os.path.exists(thumb_path_for(upload_dir, filename)):
            if make_thumbnail(path, upload_dir, filename):
                thumbs += 1
    return optimized, thumbs, saved
