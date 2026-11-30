# Cambios – rediseño profesional

> Ronda 1: diseño del catálogo y del panel. Ronda 2: lo que está al final, en *Ronda 2*.

## Catálogo público (`/catalogo`)
- Diseño nuevo alineado al logo (degradé turquesa → azul → violeta), tipografías Bricolage Grotesque + Inter.
- Hero con collage de productos, franja de beneficios, filtros por categoría (con contador), buscador sin acentos y orden.
- Tarjetas nuevas: foto 4:5, al pasar el mouse muestra la 2.ª foto, etiquetas "Nuevo" y "Hasta -X%", botón "Agregar al carrito" rápido.
- Ficha de producto con galería (flechas, miniaturas, swipe en celular, video integrado), tabla de precios por cantidad, cantidad +/-, "Consultar por WhatsApp" y "Compartir".
- **Cada producto tiene su propio link** (`/catalogo/p/ID-nombre`): al compartirlo por WhatsApp o Instagram aparece la foto y el nombre del producto.
- Carrito lateral que se guarda aunque el cliente cierre la página, con descuentos por cantidad en vivo y aviso "sumá N más y pagás $X".
- Checkout en 3 pasos dentro del carrito, con campo de **comentarios** (color, medidas, zona) y pantalla final con código de seguimiento y botón para avisarte por WhatsApp.
- Secciones "Cómo comprar", "Pedidos a medida" y "Preguntas frecuentes" (los métodos de pago salen de tu Configuración).
- Precios en formato argentino ($ 14.900), SEO (datos estructurados, sitemap con cada producto) y versión para celular cuidada.

## Páginas públicas secundarias
- **Cotizar** (`/cotizar`): diseño en dos columnas, arrastrar y soltar archivos, validaciones claras.
- **Seguimiento** (`/seguimiento/CODIGO`): barra de progreso, línea de tiempo y buscador si el código no existe. El footer del catálogo también permite buscar por código.
- **Login**: nuevo diseño, "mantener sesión iniciada", ver/ocultar contraseña y vuelve a la página que pediste.

## Panel de gestión
- Se reemplazó AdminLTE (chocaba con Bootstrap 5) por un diseño propio: menú lateral agrupado, contadores de pedidos web y cotizaciones nuevas, menú tipo cajón en el celular.
- **Panel principal** rehecho: avisos de lo pendiente, KPIs, gráficos con la paleta de la marca, pedidos web pendientes, stock de filamento, últimas ventas y desglose de costos.
- **Pedidos web**: resumen arriba, link directo al WhatsApp del cliente, comentarios visibles, cuánto falta para que venza cada pedido y avisos sin ventanas emergentes.
- **Reportes**: navegación por día/semana/mes con flechas y **Exportar CSV** (antes el botón daba error porque esa función no existía).
- **Ventas**: el selector de estado ahora muestra el estado real (antes siempre decía "Pendiente"), estados en español y "Ver más" en vez de listar todo junto.
- **Inventario**: tabla con foto, estado en catálogo y margen en color.
- Montos en formato argentino en todo el panel.

## Seguridad y correcciones
- **Muchas APIs internas no pedían login**: cualquiera podía crear ventas, borrar gastos o cambiar categorías. Ahora todas lo piden.
- Los roles se respetan: solo un **admin** puede entrar a Usuarios y Configuración.
- Los precios de los pedidos web **se calculan en el servidor**: antes el navegador mandaba el total y se podía manipular. Además, el carrito ahora usa los descuentos que configuraste (antes usaba 10/15/20% fijos).
- La clave de sesión ya no es fija en el código: se toma de la variable de entorno `SECRET_KEY` o se genera sola en `instance/secret_key`.
- El "crecimiento mensual" del panel ahora compara contra el mismo tramo del mes anterior (antes daba casi siempre negativo a mitad de mes).
- Los nombres que escriben los clientes se escapan antes de mandarlos a Telegram.

## Ronda 2

### Catálogo
- **Colores por producto:** marcás en qué colores lo hacés y el cliente elige uno antes de agregar al carrito. El color aparece en el pedido.
- Sección **"También te puede gustar"** dentro de cada ficha, con productos de la misma categoría.
- Fotos más livianas: al subirlas se achican, se enderezan (fotos de celular) y se genera una miniatura para las tarjetas. Las de Google Drive también se piden en tamaño chico.
- Páginas de error propias (404 y 500) con la marca, en vez de la pantalla blanca de Flask.
- Se puede "instalar" en el celular como app (ícono y nombre propios).
- Ajustes para iPhone/Safari: zoom al escribir, alto de pantalla y barra inferior.

### Panel
- Página nueva **Filamentos**: rollos con color, cuánto queda, costo por kg, ajuste por peso, registro de impresiones fallidas y compra anotada en Gastos automáticamente.
- En *Productos* ahora elegís **impresora y filamento** desde una lista (antes la impresora quedaba vacía siempre).
- Botón **Compartir** con link, WhatsApp y **código QR** descargable del catálogo.
- **Email al cliente** cuando cambiás el estado de su pedido (opcional, en Configuración; usa la cuenta de Gmail que ya tenías para los backups).
- *Categorías*: renombrar o borrar una categoría ahora mueve sus productos (antes quedaban huérfanos).
- *Gastos*: resumen del mes y por categoría.
- *Configuración*: los métodos de pago ahora se guardan bien; si dejás vacía la contraseña de email, se conserva la anterior.
- *Productos*: ya no exige peso y horas para guardar, así podés editar lo que cargaste desde el celular.
- Panel completo traducido al inglés (botón del globo).

### Seguridad y base de datos
- **Protección CSRF** en todos los formularios y APIs del panel.
- Límite de intentos de login y de pedidos por persona, que funciona bien detrás de PythonAnywhere.
- **Se eliminó el código que borraba la base de datos** si encontraba un error al arrancar. Ahora la app agrega sola las columnas nuevas y guarda una **copia diaria** en `instance/backups/` (se guardan las últimas 7).
- Primer uso: en vez de crear `admin/1234` automáticamente, aparece una pantalla para crear tu usuario.
- Al confirmar ventas, el stock de filamento ya no puede quedar negativo.

## Al publicar en PythonAnywhere
1. Seguí los pasos de `GUIA_USO.md` → *Actualizar una instalación que ya funciona* (archivos a subir, Pillow y Reload).
2. Las columnas nuevas se agregan solas a la base, sin borrar datos.
3. No hace falta configurar nada más: la clave de sesión se genera sola. Si preferís fijarla vos, agregá `os.environ['SECRET_KEY'] = 'un-texto-largo-al-azar'` al principio del archivo WSGI.
