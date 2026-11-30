/* Selector de colores disponibles de un producto (admin y carga rápida).
   Uso:
     const picker = ColorPicker(document.getElementById('productColors'));
     picker.get()          -> [{name, hex}, ...]
     picker.set(lista)     -> carga colores existentes
*/
(function () {
    var PRESETS = [
        ['Negro', '#1d1d1f'], ['Blanco', '#f5f5f2'], ['Gris', '#8e9097'], ['Plateado', '#c7cad1'],
        ['Rojo', '#d7263d'], ['Naranja', '#f47c20'], ['Amarillo', '#f7c531'], ['Verde', '#2e9d5b'],
        ['Verde agua', '#3cc6b8'], ['Azul', '#2f5fd0'], ['Celeste', '#7cc3ec'], ['Violeta', '#7b4fd6'],
        ['Rosa', '#f08bb8'], ['Terracota', '#c5603d'], ['Marrón', '#7a4b2a'], ['Madera', '#b98b5e'],
        ['Dorado', '#c9a227'], ['Cobre', '#b87333'], ['Transparente', '#e6eef5'], ['Multicolor', '#a06cd5']
    ];
    var CSS = '\
.cp-wrap{display:grid;gap:10px}\
.cp-selected{display:flex;flex-wrap:wrap;gap:6px;min-height:34px;align-items:center;padding:6px;border:1px solid var(--line-2,#d9dbe5);border-radius:10px;background:#fff}\
.cp-selected .cp-empty{font-size:12.5px;color:#8d91a3;padding:0 6px}\
.cp-chip{display:inline-flex;align-items:center;gap:6px;height:26px;padding:0 6px 0 4px;border-radius:999px;background:#f4f5f8;font-size:12.5px;font-weight:600;color:#12141f;cursor:grab}\
.cp-chip .sw{width:18px;height:18px;border-radius:50%;border:1px solid rgba(0,0,0,.12)}\
.cp-chip button{border:0;background:none;color:#8d91a3;font-size:12px;width:18px;height:18px;border-radius:50%;display:grid;place-items:center;padding:0;cursor:pointer}\
.cp-chip button:hover{background:#fdecef;color:#e0445a}\
.cp-presets{display:flex;flex-wrap:wrap;gap:6px}\
.cp-preset{width:28px;height:28px;border-radius:50%;border:2px solid #fff;box-shadow:0 0 0 1px #d9dbe5;cursor:pointer;position:relative;padding:0;transition:transform .12s}\
.cp-preset:hover{transform:scale(1.1)}\
.cp-preset.on{box-shadow:0 0 0 2px #0b0d18}\
.cp-preset.on::after{content:"\\2713";position:absolute;inset:0;display:grid;place-items:center;font-size:13px;font-weight:700;color:#fff;text-shadow:0 0 3px rgba(0,0,0,.6)}\
.cp-custom{display:flex;gap:6px;align-items:center}\
.cp-custom input[type=text]{flex:1;min-width:0;height:34px;border:1px solid #d9dbe5;border-radius:8px;padding:0 10px;font-size:13px}\
.cp-custom input[type=color]{width:38px;height:34px;border:1px solid #d9dbe5;border-radius:8px;padding:2px;background:#fff;cursor:pointer}\
.cp-custom button{height:34px;padding:0 12px;border-radius:8px;border:1px solid #d9dbe5;background:#fff;font-size:13px;font-weight:600;cursor:pointer}\
.cp-hint{font-size:12px;color:#8d91a3}\
@media (max-width:640px){.cp-custom input[type=text]{font-size:16px}}';

    function injectCss() {
        if (document.getElementById('cp-css')) return;
        var st = document.createElement('style'); st.id = 'cp-css'; st.textContent = CSS; document.head.appendChild(st);
    }
    function esc(s) { return String(s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }

    window.ColorPicker = function (root) {
        injectCss();
        var colors = [];
        root.innerHTML = '<div class="cp-wrap">' +
            '<div class="cp-selected"></div>' +
            '<div class="cp-presets">' + PRESETS.map(function (p) { return '<button type="button" class="cp-preset" title="' + p[0] + '" data-name="' + p[0] + '" data-hex="' + p[1] + '" style="background:' + p[1] + '"></button>'; }).join('') + '</div>' +
            '<div class="cp-custom"><input type="text" placeholder="Otro color (ej: Verde seda)" maxlength="40"><input type="color" value="#4d5ef0" title="Elegí el tono"><button type="button">Agregar</button></div>' +
            '<div class="cp-hint">Tocá los colores en los que lo hacés. Si no elegís ninguno, el cliente no ve selector de color.</div>' +
            '</div>';
        var sel = root.querySelector('.cp-selected');
        var nameIn = root.querySelector('.cp-custom input[type=text]');
        var hexIn = root.querySelector('.cp-custom input[type=color]');

        function render() {
            sel.innerHTML = colors.length ? colors.map(function (c, i) {
                return '<span class="cp-chip" draggable="true" data-i="' + i + '"><span class="sw" style="background:' + c.hex + '"></span>' + esc(c.name) + '<button type="button" data-rm="' + i + '" aria-label="Quitar">&times;</button></span>';
            }).join('') : '<span class="cp-empty">Sin colores: se vende en un único color</span>';
            root.querySelectorAll('.cp-preset').forEach(function (b) {
                b.classList.toggle('on', colors.some(function (c) { return c.name.toLowerCase() === b.dataset.name.toLowerCase(); }));
            });
        }
        function toggle(name, hex) {
            var idx = colors.findIndex(function (c) { return c.name.toLowerCase() === name.toLowerCase(); });
            if (idx >= 0) colors.splice(idx, 1); else colors.push({ name: name, hex: hex });
            render();
        }
        root.querySelectorAll('.cp-preset').forEach(function (b) { b.addEventListener('click', function () { toggle(b.dataset.name, b.dataset.hex); }); });
        root.querySelector('.cp-custom button').addEventListener('click', function () {
            var n = nameIn.value.trim(); if (!n) { nameIn.focus(); return; }
            if (!colors.some(function (c) { return c.name.toLowerCase() === n.toLowerCase(); })) colors.push({ name: n, hex: hexIn.value });
            nameIn.value = ''; render();
        });
        nameIn.addEventListener('keydown', function (e) { if (e.key === 'Enter') { e.preventDefault(); root.querySelector('.cp-custom button').click(); } });
        sel.addEventListener('click', function (e) { var b = e.target.closest('[data-rm]'); if (b) { colors.splice(+b.dataset.rm, 1); render(); } });
        // reordenar arrastrando (el primero es el que se muestra preseleccionado)
        var dragFrom = null;
        sel.addEventListener('dragstart', function (e) { var c = e.target.closest('.cp-chip'); if (c) dragFrom = +c.dataset.i; });
        sel.addEventListener('dragover', function (e) { e.preventDefault(); });
        sel.addEventListener('drop', function (e) {
            var c = e.target.closest('.cp-chip'); if (c === null || dragFrom === null) return;
            var to = +c.dataset.i; var item = colors.splice(dragFrom, 1)[0]; colors.splice(to, 0, item); dragFrom = null; render();
        });
        render();
        return {
            get: function () { return colors.slice(); },
            set: function (list) { colors = Array.isArray(list) ? list.filter(function (c) { return c && c.name; }).map(function (c) { return { name: c.name, hex: c.hex || '#c8cbd6' }; }) : []; render(); }
        };
    };
})();
