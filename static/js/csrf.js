/* Agrega el token CSRF a todas las llamadas que modifican datos (fetch, jQuery y formularios).
   El token viene en <meta name="csrf-token"> que pone el servidor. */
(function () {
    var meta = document.querySelector('meta[name="csrf-token"]');
    if (!meta) return;
    var token = meta.getAttribute('content');
    var SAFE = /^(GET|HEAD|OPTIONS|TRACE)$/i;
    var sameOrigin = function (url) {
        try { return new URL(url, window.location.href).origin === window.location.origin; } catch (e) { return true; }
    };

    if (window.fetch) {
        var originalFetch = window.fetch;
        window.fetch = function (input, init) {
            init = init || {};
            var method = (init.method || (input && input.method) || 'GET');
            var url = typeof input === 'string' ? input : (input && input.url) || '';
            if (!SAFE.test(method) && sameOrigin(url)) {
                var headers = new Headers(init.headers || (input && input.headers) || {});
                headers.set('X-CSRFToken', token);
                init.headers = headers;
            }
            return originalFetch.call(this, input, init);
        };
    }

    if (window.jQuery) {
        jQuery.ajaxSetup({
            beforeSend: function (xhr, settings) {
                if (!SAFE.test(settings.type) && sameOrigin(settings.url)) xhr.setRequestHeader('X-CSRFToken', token);
            }
        });
    }

    var addToForms = function () {
        document.querySelectorAll('form').forEach(function (form) {
            if ((form.getAttribute('method') || '').toLowerCase() !== 'post') return;
            if (form.querySelector('input[name="csrf_token"]')) return;
            var input = document.createElement('input');
            input.type = 'hidden'; input.name = 'csrf_token'; input.value = token;
            form.appendChild(input);
        });
    };
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', addToForms); else addToForms();
})();
