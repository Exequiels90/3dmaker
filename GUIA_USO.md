# Guía de uso

Sistema de gestión del taller + catálogo público con pedidos online.

- **Catálogo público:** `tudominio/` o `tudominio/catalogo`
- **Panel de gestión:** `tudominio/login`

---

## 1. Publicar o actualizar en PythonAnywhere

### Actualizar una instalación que ya funciona

1. En la pestaña **Files**, entrá a la carpeta del proyecto (por ejemplo `/home/TU_USUARIO/mysite`).
2. Subí y reemplazá estos archivos y carpetas:
   - `app.py`, `models.py`, `routes.py`, `extensions.py`, `images.py`, `emails.py`, `requirements.txt`
   - la carpeta `templates/` completa
   - la carpeta `static/css/` y la carpeta `static/js/` (son nuevas)
   - la carpeta `scripts/` (nueva) y `translations/` (con los `.mo` actualizados)
   - **No** subas ni reemplaces `so.sqlite`: es tu base de datos con todos tus datos.
3. Abrí una consola **Bash** y comprobá que Pillow esté instalado (sirve para optimizar fotos):
   ```bash
   python3 -c "import PIL; print('Pillow OK')"
   ```
   Si da error: `pip3 install --user Pillow`
4. En la pestaña **Web**, tocá **Reload**.
5. Entrá a la web. La base se actualiza sola al arrancar: agrega las columnas nuevas sin borrar nada y guarda una copia de seguridad diaria en `instance/backups/`.
6. Opcional, una sola vez: optimizá las fotos que ya tenías subidas.
   ```bash
   cd /home/TU_USUARIO/mysite
   python3 scripts/optimizar_imagenes.py
   ```

### Archivos viejos que podés borrar

Ya no se usan, y algunos borraban la base de datos:
`cleanup_db.py`, `fix_db.py`, `recreate_db.py`, `recreate_db.bat`, `create_admin.py`, `create_admin_user.py`, `migrate_pythonanywhere.py`, `migrate_whatsapp.py`, `SOLUCION_ERROR.md`, `templates/base.html`, `templates/producto_detalle.html`.
`instrucciones.md` quedó como `docs/especificacion_original.md`.

### Instalación desde cero

1. Subí el proyecto a una carpeta (por ejemplo `/home/TU_USUARIO/mysite`).
2. Consola Bash: `pip3 install --user -r requirements.txt`
3. Pestaña **Web** → *Add a new web app* → *Manual configuration* → la versión de Python más nueva.
4. Editá el archivo **WSGI** (link en la pestaña Web) y dejalo así:
   ```python
   import sys
   path = '/home/TU_USUARIO/mysite'
   if path not in sys.path:
       sys.path.insert(0, path)
   from app import create_app
   application = create_app()
   ```
5. En **Static files** agregá: URL `/static/` → carpeta `/home/TU_USUARIO/mysite/static` (así las fotos y estilos cargan más rápido).
6. **Reload**, entrá a tu dominio y vas a ver la pantalla de bienvenida para **crear tu usuario administrador**.

### Si te olvidaste la contraseña

```bash
cd /home/TU_USUARIO/mysite
python3 scripts/crear_admin.py
```
Te pide usuario y contraseña nueva. Si el usuario existe, le cambia la contraseña.

---

## 2. Uso diario

### Cargar productos
- **Desde el celular:** *Carga rápida*. Sacás la foto, ponés nombre y precio, y listo. La foto se optimiza sola.
- **Desde la PC:** *Productos* → *Nuevo producto*. Ahí completás los costos (peso, horas, impresora y filamento) para ver costo, margen y precio sugerido. Si elegís el filamento, el costo de material se calcula solo y el stock se descuenta al vender.
- **Colores:** en la ficha del producto, tocá los colores en los que lo hacés. El cliente tiene que elegir uno antes de agregar al carrito. Si no marcás ninguno, no aparece selector.
- **Fotos:** la primera es la principal. Si subís dos o más, en el catálogo la segunda aparece al pasar el mouse por la tarjeta.

### Filamentos
- En *Filamentos* ves cada rollo con su color, cuánto queda y cuánto te costó el kilo. Los que bajan del 15% aparecen como **Reponer** y también en el panel principal.
- **Agregar rollo:** tipo, marca, color, peso y precio. Si dejás marcado *Anotar también la compra en Gastos*, se carga solo el gasto.
- **Ajustar:** pesás el rollo, le restás el carrete vacío (≈ 200 g) y ponés lo que queda. Si pusiste uno nuevo igual, tocá *Puse un rollo nuevo igual*.
- **Falla:** cuando una impresión sale mal, anotá los gramos perdidos. Se descuentan del stock y suman al "desperdicio del año".

### Compartir el catálogo
El botón **Compartir** de arriba muestra el link del catálogo, un botón para mandarlo por WhatsApp y un **código QR** para descargar e imprimir (stand, local, packaging).

### Pedidos web
1. Llega el pedido: aviso por Telegram (si está activado) y contador en el menú.
2. En *Pedidos web* tenés el WhatsApp del cliente a un clic, sus comentarios y el color elegido de cada producto.
3. **Confirmar** crea la venta y descuenta el stock de filamento.
4. Cambiá el **estado de seguimiento** (En cola → Imprimiendo → Listo para retirar → Entregado). El cliente lo ve en su link y, si activaste el aviso por email y dejó su email, le llega un correo.
5. Los pedidos pendientes vencen a las 48 horas si no se confirman.

### Cotizaciones a medida
Llegan desde el botón *Pedir a medida* del catálogo, con archivo o link opcional. En *Cotizaciones* las filtrás por estado, descargás el archivo y respondés por WhatsApp o email.

### Precios y descuentos
- Los descuentos por cantidad se configuran en *Configuración → Descuentos*, y cada producto puede tener los suyos.
- El descuento se calcula sumando todas las unidades del mismo producto, aunque sean de distintos colores.
- El precio final siempre lo calcula el servidor, así que nadie puede cambiarlo desde el navegador.

### Reportes
*Reportes* muestra día, semana o mes, con flechas para ir a períodos anteriores. **Exportar CSV** descarga el detalle para abrirlo en Excel.

---

## 3. Configuración (solo administradores)

- **Costos y precios:** tarifa de luz, hora de trabajo, margen y recargo por fallas.
- **Tu negocio:** nombre, logo, Instagram y WhatsApp (formato `https://wa.me/549...`).
- **Métodos de pago:** aparecen en las preguntas frecuentes del catálogo.
- **Avisos:**
  - **Telegram:** te avisa a vos de cada pedido o cotización. El token te lo da @BotFather y el Chat ID, @userinfobot.
  - **Email al cliente:** cuando cambiás el estado de seguimiento. Usa la cuenta de Gmail de la sección Backup.
- **Backup por email:** cuenta de Gmail + *contraseña de aplicación* (se genera en myaccount.google.com/apppasswords con la verificación en 2 pasos activada). Para que se envíe solo, en PythonAnywhere → **Tasks** programá semanalmente:
  `python3 /home/TU_USUARIO/mysite/backup.py`

**Usuarios:** el *administrador* ve todo. El *vendedor* carga ventas, productos y gastos, pero no entra a Configuración ni Usuarios. Siempre queda al menos un administrador.

---

## 4. Seguridad incluida

- Todas las APIs internas piden login, y las acciones del panel llevan protección CSRF.
- Límite de intentos por visitante en login, pedidos y cotizaciones. Usa la IP real que informa PythonAnywhere.
- Contraseñas con hash. La clave de sesión se genera sola en `instance/secret_key`; también se puede definir con la variable `SECRET_KEY`.
- Copia diaria de la base en `instance/backups/` (se guardan las últimas 7). La app **nunca** borra la base automáticamente.

---

## 5. Problemas frecuentes

| Problema | Qué hacer |
|---|---|
| Error después de actualizar | Pestaña Web → *Error log*. Si falta un paquete, `pip3 install --user -r requirements.txt` y Reload. |
| Las fotos de Drive no se ven | El archivo tiene que estar compartido como "Cualquier persona con el enlace". |
| No llegan los emails | Revisá que la contraseña sea *de aplicación* (16 letras) y probá el botón "Enviar backup de prueba". |
| "Hiciste demasiados intentos" | Es el límite antispam. Se libera solo en unos minutos. |
| Quiero volver a una copia anterior | En `instance/backups/` está la copia de cada día. Copiala sobre `so.sqlite` y tocá Reload. |
