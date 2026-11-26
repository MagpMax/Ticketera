// Obtiene los contadores SLA presentes en el listado.
(() => {
    const contadores = Array.from(
        document.querySelectorAll(".sla-countdown")
    );
    const relojCliente = typeof performance !== "undefined"
        ? () => performance.now()
        : () => Date.now();
    const ahoraClienteInicial = relojCliente();
    const MILISEGUNDOS_DIA = 86400000;
    const clasesSla = [
        "sla-neutral",
        "sla-verde",
        "sla-amarillo",
        "sla-rojo",
        "sla-vencido"
    ];
    const activos = [];

    const establecerEstado = (contador, clase, texto) => {
        contador.classList.remove(...clasesSla);
        contador.classList.add(clase);
        contador.textContent = texto;
        contador.setAttribute("aria-label", texto);
    };

    // Convierte los segundos restantes o vencidos a días y HH:MM:SS.
    const formatearTiempo = (segundos) => {
        const total = Math.ceil(Math.abs(segundos));
        const dias = Math.floor(total / 86400);
        const horas = Math.floor((total % 86400) / 3600);
        const minutos = Math.floor((total % 3600) / 60);
        const segundosRestantes = total % 60;
        const reloj = [horas, minutos, segundosRestantes]
            .map(valor => String(valor).padStart(2, "0"))
            .join(":");

        return dias > 0 ? `${dias}d ${reloj}` : reloj;
    };

    const analizarHorario = (contador) => {
        const dias = new Set(
            String(contador.dataset.diasHabilitados || "")
                .split(",")
                .filter(dia => /^[0-6]$/.test(dia))
                .map(Number)
        );
        const minutosDelDia = (valor) => {
            const coincidencia = /^([01]\d|2[0-3]):([0-5]\d)$/.exec(valor || "");
            return coincidencia
                ? Number(coincidencia[1]) * 60 + Number(coincidencia[2])
                : NaN;
        };
        const es24x7 = contador.dataset.es24x7 === "true";
        const horaInicio = minutosDelDia(contador.dataset.horaInicio);
        const horaFin = minutosDelDia(contador.dataset.horaFin);

        return {
            es24x7,
            dias,
            horaInicio,
            horaFin,
            valido: es24x7 || (
                dias.size > 0
                && Number.isFinite(horaInicio)
                && Number.isFinite(horaFin)
                && horaInicio !== horaFin
            )
        };
    };

    const obtenerDiaSemana = (fechaUtc) => (
        new Date(fechaUtc).getUTCDay() + 6
    ) % 7;

    const estaEnHorario = (fechaUtc, horario) => {
        if (horario.es24x7) return true;
        if (!horario.valido) return false;

        const fecha = new Date(fechaUtc);
        const dia = obtenerDiaSemana(fechaUtc);
        const minuto = fecha.getUTCHours() * 60 + fecha.getUTCMinutes();
        if (horario.horaInicio < horario.horaFin) {
            return (
                horario.dias.has(dia)
                && horario.horaInicio <= minuto
                && minuto < horario.horaFin
            );
        }

        const diaAnterior = (dia + 6) % 7;
        return (
            (horario.dias.has(dia) && minuto >= horario.horaInicio)
            || (horario.dias.has(diaAnterior) && minuto < horario.horaFin)
        );
    };

    // Cuenta las intersecciones entre el intervalo y las ventanas laborales.
    const segundosEfectivosEntre = (inicioUtc, finUtc, horario) => {
        if (finUtc <= inicioUtc) return 0;
        if (horario.es24x7) return (finUtc - inicioUtc) / 1000;
        if (!horario.valido) return 0;

        const cruzaMedianoche = horario.horaInicio > horario.horaFin;
        const fechaInicio = new Date(inicioUtc);
        const fechaFin = new Date(finUtc);
        let diaUtc = Date.UTC(
            fechaInicio.getUTCFullYear(),
            fechaInicio.getUTCMonth(),
            fechaInicio.getUTCDate()
        );
        const ultimoDiaUtc = Date.UTC(
            fechaFin.getUTCFullYear(),
            fechaFin.getUTCMonth(),
            fechaFin.getUTCDate()
        );
        if (cruzaMedianoche) diaUtc -= MILISEGUNDOS_DIA;

        let segundos = 0;
        for (; diaUtc <= ultimoDiaUtc; diaUtc += MILISEGUNDOS_DIA) {
            if (!horario.dias.has(obtenerDiaSemana(diaUtc))) continue;

            const inicioVentana = diaUtc + horario.horaInicio * 60000;
            const finVentana = diaUtc
                + (cruzaMedianoche ? MILISEGUNDOS_DIA : 0)
                + horario.horaFin * 60000;
            const inicioTramo = Math.max(inicioUtc, inicioVentana);
            const finTramo = Math.min(finUtc, finVentana);
            if (finTramo > inicioTramo) {
                segundos += (finTramo - inicioTramo) / 1000;
            }
        }
        return segundos;
    };

    // Recalcula el saldo usando solo el tiempo acumulado dentro del horario SLA.
    const actualizarContador = ({
        contador,
        segundosRestantesIniciales,
        serverNowEpoch,
        serverNowLocal,
        slaEnHorarioInicial,
        horario,
        duracionSegundos,
        porcentajeVerde,
        porcentajeAmarillo
    }) => {
        const ahoraServidorEpoch = serverNowEpoch
            + relojCliente() - ahoraClienteInicial;
        const ahoraServidorLocal = serverNowLocal
            + (ahoraServidorEpoch - serverNowEpoch);
        const segundosLaboralesTranscurridos = segundosEfectivosEntre(
            serverNowLocal,
            ahoraServidorLocal,
            horario
        );
        const segundosRestantes = (
            segundosRestantesIniciales - segundosLaboralesTranscurridos
        );
        const enHorario = ahoraServidorLocal - serverNowLocal < 1000
            ? slaEnHorarioInicial
            : estaEnHorario(ahoraServidorLocal, horario);
        const textoFueraHorario = (texto) => (
            enHorario ? texto : `Fuera de horario · ${texto}`
        );

        if (segundosRestantes <= 0) {
            establecerEstado(
                contador,
                "sla-vencido",
                textoFueraHorario(
                    `Vencido -${formatearTiempo(segundosRestantes)}`
                )
            );
            contador.classList.toggle("sla-fuera-horario", !enHorario);
            return;
        }

        const porcentajeRestante = (
            segundosRestantes / duracionSegundos
        ) * 100;
        const clase = porcentajeRestante >= porcentajeVerde
            ? "sla-verde"
            : porcentajeRestante >= porcentajeAmarillo
                ? "sla-amarillo"
                : "sla-rojo";
        establecerEstado(
            contador,
            clase,
            textoFueraHorario(formatearTiempo(segundosRestantes))
        );
        contador.classList.toggle("sla-fuera-horario", !enHorario);
    };

    // Mantiene sin cuenta regresiva los tickets que no tienen un SLA activo.
    contadores.forEach(contador => {
        if (contador.dataset.tieneSla !== "true") {
            establecerEstado(contador, "sla-neutral", "Sin SLA");
            return;
        }
        if (contador.dataset.estado === "Abierto") {
            establecerEstado(contador, "sla-neutral", "Sin iniciar");
            return;
        }
        if (contador.dataset.estado === "Cerrado") {
            establecerEstado(contador, "sla-neutral", "Finalizado");
            return;
        }
        if (contador.dataset.estado !== "En Progreso") {
            establecerEstado(contador, "sla-neutral", contador.dataset.estado);
            return;
        }

        const fechaInicio = contador.dataset.fechaEnProgreso
            ? Number(contador.dataset.fechaEnProgreso) : NaN;
        const minutosSla = contador.dataset.minutosSla
            ? Number(contador.dataset.minutosSla) : NaN;
        if (!Number.isFinite(fechaInicio)) {
            establecerEstado(contador, "sla-neutral", "Sin fecha de inicio");
            return;
        }
        if (!Number.isFinite(minutosSla) || minutosSla <= 0) {
            establecerEstado(contador, "sla-neutral", "SLA sin duración");
            return;
        }

        // Usa la fecha y hora locales del servidor para evaluar el horario SLA.
        const porcentajeVerde = Number(contador.dataset.pctVerde);
        const porcentajeAmarillo = Number(contador.dataset.pctAmarillo);
        const segundosRestantesIniciales = Number(
            contador.dataset.segundosRestantes
        );
        const serverNowEpoch = Number(contador.dataset.serverNow);
        const serverNowLocal = Date.parse(
            `${contador.dataset.serverNowLocal}Z`
        );
        const horario = analizarHorario(contador);
        if (!Number.isFinite(segundosRestantesIniciales)) {
            establecerEstado(contador, "sla-neutral", "SLA sin tiempo calculado");
            return;
        }
        if (
            !Number.isFinite(serverNowEpoch)
            || !Number.isFinite(serverNowLocal)
            || !horario.valido
        ) {
            establecerEstado(contador, "sla-neutral", "Horario SLA inválido");
            return;
        }
        const activo = {
            contador,
            segundosRestantesIniciales,
            serverNowEpoch,
            serverNowLocal,
            slaEnHorarioInicial: contador.dataset.slaEnHorario === "true",
            duracionSegundos: minutosSla * 60,
            horario,
            porcentajeVerde: Number.isFinite(porcentajeVerde)
                ? porcentajeVerde : 70,
            porcentajeAmarillo: Number.isFinite(porcentajeAmarillo)
                ? porcentajeAmarillo : 30,
        };
        activos.push(activo);
        actualizarContador(activo);
    });

    // Actualiza cada segundo todos los contadores que sí están en curso.
    if (activos.length > 0) {
        window.setInterval(() => {
            activos.forEach(actualizarContador);
        }, 1000);
    }
})();
