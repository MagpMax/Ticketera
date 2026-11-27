from sqlalchemy import inspect, text


_COLUMNAS_HORARIO_SLA = {
    "LunesJuevesActivo": 'BOOLEAN NOT NULL DEFAULT 0',
    "LunesJuevesHoraInicio": "VARCHAR(5) NOT NULL DEFAULT '09:00'",
    "LunesJuevesHoraFin": "VARCHAR(5) NOT NULL DEFAULT '18:00'",
    "ViernesActivo": 'BOOLEAN NOT NULL DEFAULT 0',
    "ViernesHoraInicio": "VARCHAR(5) NOT NULL DEFAULT '09:00'",
    "ViernesHoraFin": "VARCHAR(5) NOT NULL DEFAULT '18:00'",
}


def migrar_horario_sla_legacy(connection):
    columnas = {
        columna["name"]
        for columna in inspect(connection).get_columns("SlaConfig")
    }
    faltantes = _COLUMNAS_HORARIO_SLA.keys() - columnas
    if not faltantes:
        return False

    for nombre in faltantes:
        connection.execute(text(
            f'ALTER TABLE "SlaConfig" ADD COLUMN "{nombre}" '
            f'{_COLUMNAS_HORARIO_SLA[nombre]}'
        ))

    dias = (
        '"DiasHabilitados"'
        if "DiasHabilitados" in columnas else "'0,1,2,3,4'"
    )
    es_24x7 = '"Es24x7"' if "Es24x7" in columnas else "0"
    hora_inicio = '"HoraInicio"' if "HoraInicio" in columnas else "'09:00'"
    hora_fin = '"HoraFin"' if "HoraFin" in columnas else "'18:00'"
    filas = connection.execute(text(
        f'''SELECT "IdSlaConfig", "Activo", {es_24x7}, {dias},
                   {hora_inicio}, {hora_fin}
            FROM "SlaConfig"'''
    )).fetchall()

    for fila in filas:
        dias_legacy = {
            int(dia)
            for dia in (fila[3] or "").split(",")
            if dia.isdigit() and 0 <= int(dia) <= 6
        }
        es_24x7_actual = bool(fila[2])
        lunes_jueves_activo = (
            not es_24x7_actual and bool(dias_legacy.intersection({0, 1, 2, 3}))
        )
        viernes_activo = not es_24x7_actual and 4 in dias_legacy
        activo = bool(fila[1])
        if not es_24x7_actual and not lunes_jueves_activo and not viernes_activo:
            activo = False

        connection.execute(text(
            '''UPDATE "SlaConfig"
               SET "LunesJuevesActivo" = :lunes_jueves_activo,
                   "LunesJuevesHoraInicio" = :hora_inicio,
                   "LunesJuevesHoraFin" = :hora_fin,
                   "ViernesActivo" = :viernes_activo,
                   "ViernesHoraInicio" = :hora_inicio,
                   "ViernesHoraFin" = :hora_fin,
                   "Activo" = :activo
               WHERE "IdSlaConfig" = :sla_id'''
        ), {
            "lunes_jueves_activo": lunes_jueves_activo,
            "hora_inicio": fila[4] or "09:00",
            "hora_fin": fila[5] or "18:00",
            "viernes_activo": viernes_activo,
            "activo": activo,
            "sla_id": fila[0],
        })

    return True
