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
        const minutosDelDia = (valor) => {
            const coincidencia = /^([01]\d|2[0-3]):([0-5]\d)$/.exec(valor || "");
            return coincidencia
                ? Number(coincidencia[1]) * 60 + Number(coincidencia[2])
                : NaN;
        };
        const es24x7 = contador.dataset.es24x7 === "true";
        const rangos = [];
        if (contador.dataset.lunesJuevesActivo === "true") {
            rangos.push({
                dias: new Set([0, 1, 2, 3]),
                horaInicio: minutosDelDia(
                    contador.dataset.lunesJuevesHoraInicio
                ),
                horaFin: minutosDelDia(
                    contador.dataset.lunesJuevesHoraFin
                )
            });
        }
        if (contador.dataset.viernesActivo === "true") {
            rangos.push({
                dias: new Set([4]),
                horaInicio: minutosDelDia(
                    contador.dataset.viernesHoraInicio
                ),
                horaFin: minutosDelDia(
                    contador.dataset.viernesHoraFin
                )
            });
        }

        return {
            es24x7,
            rangos,
            valido: es24x7 || (
                rangos.length > 0
                && rangos.every(rango => (
                    Number.isFinite(rango.horaInicio)
                    && Number.isFinite(rango.horaFin)
                    && rango.horaInicio !== rango.horaFin
                ))
            )
        };
    };

    const obtenerDiaSemana = (fechaUtc) => (
        new Date(fechaUtc).getUTCDay() + 6
    ) % 7;

    const inicioDiaUtc = (fechaUtc) => {
        const fecha = new Date(fechaUtc);
        return Date.UTC(
            fecha.getUTCFullYear(),
            fecha.getUTCMonth(),
            fecha.getUTCDate()
        );
    };

    const ventanasDelDia = (diaUtc, horario) => {
        const diaSemana = obtenerDiaSemana(diaUtc);
        return horario.rangos
            .filter(rango => rango.dias.has(diaSemana))
            .map(rango => {
                const cruzaMedianoche = (
                    rango.horaFin <= rango.horaInicio
                );
                const inicio = diaUtc + rango.horaInicio * 60000;
                let fin = diaUtc
                    + (cruzaMedianoche ? MILISEGUNDOS_DIA : 0)
                    + rango.horaFin * 60000;
                if (diaSemana === 4 && cruzaMedianoche) {
                    fin = diaUtc + MILISEGUNDOS_DIA;
                }
                return [inicio, fin];
            });
    };

    const ventanasEntreDias = (inicioUtc, finUtc, horario) => {
        let diaUtc = inicioDiaUtc(inicioUtc) - MILISEGUNDOS_DIA;
        const ultimoDiaUtc = inicioDiaUtc(finUtc);
        const ventanas = [];
        for (; diaUtc <= ultimoDiaUtc; diaUtc += MILISEGUNDOS_DIA) {
            ventanas.push(...ventanasDelDia(diaUtc, horario));
        }
        return ventanas;
    };

    const estaEnHorario = (fechaUtc, horario) => {
        if (horario.es24x7) return true;
        if (!horario.valido) return false;
        return ventanasEntreDias(fechaUtc, fechaUtc, horario)
            .some(([inicio, fin]) => inicio <= fechaUtc && fechaUtc < fin);
    };

    // Cuenta las intersecciones sin duplicar ventanas que se solapan.
    const segundosEfectivosEntre = (inicioUtc, finUtc, horario) => {
        if (finUtc <= inicioUtc) return 0;
        if (horario.es24x7) return (finUtc - inicioUtc) / 1000;
        if (!horario.valido) return 0;

        const tramos = ventanasEntreDias(
            inicioUtc,
            finUtc,
            horario
        ).map(([inicioVentana, finVentana]) => [
            Math.max(inicioUtc, inicioVentana),
            Math.min(finUtc, finVentana)
        ]).filter(([inicio, fin]) => fin > inicio);
        tramos.sort((a, b) => a[0] - b[0]);

        let segundos = 0;
        let finTramoAnterior = null;
        tramos.forEach(([inicio, fin]) => {
            const inicioSinSolapamiento = finTramoAnterior === null
                ? inicio
                : Math.max(inicio, finTramoAnterior);
            if (fin > inicioSinSolapamiento) {
                segundos += (fin - inicioSinSolapamiento) / 1000;
            }
            finTramoAnterior = finTramoAnterior === null
                ? fin : Math.max(finTramoAnterior, fin);
        });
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

    // Actualiza cada segundo todos los contadores que están en curso.
    if (activos.length > 0) {
        window.setInterval(() => {
            activos.forEach(actualizarContador);
        }, 1000);
    }
})();
