# Ex3D · Gestión de taller de impresión 3D + catálogo online

Aplicación Flask para administrar un taller de impresión 3D (costos reales, stock de filamento, ventas, gastos y reportes) con un **catálogo público** donde los clientes arman su pedido, eligen color y siguen su estado online.

| Catálogo | Panel |
|---|---|
| ![Catálogo](docs/catalogo.jpg) | ![Panel](docs/panel.jpg) |

<sub>Capturas con datos de ejemplo.</sub>

## Qué incluye

**Catálogo público** (`/catalogo`)
- Búsqueda, filtros por categoría, ficha de producto con galería y video, y link propio por producto que se comparte con foto.
- Colores por producto, descuentos por cantidad en vivo y carrito que se guarda aunque el cliente cierre la página.
- Pedido sin cuenta ni pago online, con código y página de seguimiento (`/seguimiento/CODIGO`).
- Formulario de presupuesto a medida con subida de archivos STL, OBJ, 3MF, STEP, foto o PDF (`/cotizar`).
- SEO: datos estructurados, sitemap y vista previa al compartir. Pensado para celular.

**Panel de gestión**
- Dashboard con KPIs, gráficos, pendientes y stock.
- Pedidos web con WhatsApp del cliente a un clic, cotizaciones, ventas, gastos y reportes exportables a CSV.
- Productos con costo calculado: material, luz, amortización, mano de obra y adicionales. Margen y precio sugerido.
- Carga rápida de productos desde el celular, con fotos optimizadas automáticamente.
- Avisos por Telegram, email al cliente cuando avanza su pedido y backup por email.
- Roles admin/vendedor. Español e inglés.

## Correr en tu PC

```bash
pip install -r requirements.txt
python app.py
```
Abrí http://localhost:5000. La primera vez te pide crear el usuario administrador.

## Estructura

```
app.py            Arranque, seguridad (CSRF, límites), migración automática y backup diario
routes.py         Rutas del panel, del catálogo y APIs
models.py         Modelos SQLAlchemy y cálculo de costos y precios
images.py         Optimización de fotos y miniaturas
emails.py         Email al cliente cuando cambia el estado del pedido
extensions.py     Límite de intentos (usa la IP real detrás del proxy de PythonAnywhere)
backup.py         Backup por email, para programarlo en PythonAnywhere → Tasks
scripts/          crear_admin.py (crear o recuperar admin) · optimizar_imagenes.py
templates/        Plantillas (catálogo, páginas públicas y panel)
static/css, js    Estilos del panel y de las páginas públicas, CSRF y selector de colores
translations/     Traducciones (es / en)
```

En **[GUIA_USO.md](GUIA_USO.md)** está el paso a paso para publicar en PythonAnywhere y usarlo día a día. En **[CAMBIOS.md](CAMBIOS.md)** está todo lo que cambió en el rediseño.
