(() => {
    // Cambiar este parámetro para modificar cuánto duran los avisos
    const DURACION_NOTIFICACION_MS = 5000;
    const SELECTOR_NOTIFICACIONES = ".flash-notification";

    const programarCierre = (notificacion) => {
        if (notificacion.dataset.cierreProgramado === "true") return;
        notificacion.dataset.cierreProgramado = "true";
        window.setTimeout(() => notificacion.remove(), DURACION_NOTIFICACION_MS);
    };

    const buscarNotificaciones = (nodo) => {
        if (!(nodo instanceof Element)) return;
        if (nodo.matches(SELECTOR_NOTIFICACIONES)) programarCierre(nodo);
        nodo.querySelectorAll(SELECTOR_NOTIFICACIONES).forEach(programarCierre);
    };

    document.querySelectorAll(SELECTOR_NOTIFICACIONES).forEach(programarCierre);
    document.addEventListener("click", (evento) => {
        if (evento.target.closest(".notification-dismiss")) {
            evento.target.closest(".bulk-notification")?.remove();
        }
    });
    new MutationObserver((cambios) => {
        cambios.forEach((cambio) => {
            cambio.addedNodes.forEach(buscarNotificaciones);
        });
    }).observe(document.body, { childList: true, subtree: true });
})();
