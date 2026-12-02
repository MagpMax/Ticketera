document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-user-select-id]").forEach(function (empresaSelect) {
        const usuarioSelect = document.getElementById(
            empresaSelect.dataset.userSelectId
        );
        if (!usuarioSelect) {
            return;
        }

        const opcionTodos = usuarioSelect.options[0];
        const opcionesUsuarios = Array.from(usuarioSelect.options).slice(1);

        function filtrarUsuarios() {
            const usuarioSeleccionado = usuarioSelect.value;
            const opcionesFiltradas = opcionesUsuarios.filter(opcion => (
                !empresaSelect.value
                || opcion.dataset.empresaId === empresaSelect.value
            ));

            usuarioSelect.replaceChildren(opcionTodos, ...opcionesFiltradas);
            usuarioSelect.value = opcionesFiltradas.some(
                opcion => opcion.value === usuarioSeleccionado
            )
                ? usuarioSeleccionado
                : "";
        }

        empresaSelect.addEventListener("change", filtrarUsuarios);
        filtrarUsuarios();
    });
});
