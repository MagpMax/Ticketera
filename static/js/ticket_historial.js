(() => {
    const modal = document.getElementById("modalHistorialTicket");
    const cerrar = document.getElementById("cerrarHistorialTicket");
    const estado = document.getElementById("historialEstado");
    const wrapper = document.getElementById("historialTablaWrapper");
    const movimientos = document.getElementById("historialMovimientos");
    const titulo = document.getElementById("modalHistorialTitulo");

    const campos = [
        "estado_anterior",
        "estado_nuevo",
        "fecha_cambio",
        "usuario",
        "observacion"
    ];


    const mostrarHistorial = historial => {
        movimientos.replaceChildren();

        historial.forEach(item => {
            const fila = document.createElement("tr");

            campos.forEach(campo => {
                const celda = document.createElement("td");
                const valor = item[campo] || "—";

                if (campo === "estado_anterior" || campo === "estado_nuevo") {
    const etiqueta = document.createElement("span");

    const estadoClase = {
        "Abierto": "estado-abierto",
        "En Progreso": "estado-progreso",
        "Cerrado": "estado-cerrado"
    };

    etiqueta.className =
        "historial-estado-badge " +
        (estadoClase[valor] || "estado-sin-definir");

    etiqueta.textContent = valor;

            if (campo === "estado_nuevo") {
                const destino = document.createElement("div");
                destino.className = "historial-estado-destino";

                const flecha = document.createElement("span");
                flecha.className = "historial-estado-flecha";
                flecha.textContent = "→";
                flecha.setAttribute("aria-hidden", "true");

                destino.appendChild(flecha);
                destino.appendChild(etiqueta);
                celda.appendChild(destino);
            } else {
                celda.appendChild(etiqueta);
            }
        } else {
            celda.textContent = valor;
        }

                fila.appendChild(celda);
            });

            movimientos.appendChild(fila);
        });

        wrapper.hidden = historial.length === 0;

        estado.textContent = historial.length
            ? ""
            : "Este ticket todavía no tiene movimientos registrados.";
    };


    document.querySelectorAll(".ticket-history-button").forEach(boton => {
        boton.addEventListener("click", async () => {
            modal.showModal();
            const numeroTicket = boton.dataset.ticketId;
            const tituloTicket = (boton.dataset.ticketTitle || "").trim();

            titulo.textContent = tituloTicket
                ? `Historial del ticket #${numeroTicket} - ${tituloTicket}`
                : `Historial del ticket #${numeroTicket}`;

            titulo.textContent = `Historial del ticket #${numeroTicket} - ${tituloTicket}`;

            wrapper.hidden = true;
            movimientos.replaceChildren();
            estado.textContent = "Cargando historial…";
            boton.disabled = true;

            try {
                const respuesta = await fetch(boton.dataset.url, {
                    headers: { Accept: "application/json" }
                });
                if (!respuesta.ok) {
                    throw new Error("No se pudo cargar el historial.");
                }
                const datos = await respuesta.json();
                if (!Array.isArray(datos.historial)) {
                    throw new Error("La respuesta del historial no es válida.");
                }
                mostrarHistorial(datos.historial);
            } catch (error) {
                console.error("Error al consultar el historial del ticket.", error);
                estado.textContent = error instanceof Error
                    ? error.message
                    : "No se pudo cargar el historial.";
            } finally {
                boton.disabled = false;
            }
        });
    });

    cerrar.addEventListener("click", () => modal.close());
})();