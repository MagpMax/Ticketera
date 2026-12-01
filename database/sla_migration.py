"""Rebuild SlaConfig into its definitive, ordered schema."""

from sqlalchemy import inspect


_COLUMNAS_FINALES = (
    "IdSlaConfig",
    "IdEmpresa",
    "IdGrupo",
    "IdTipoTicket",
    "TipoSla",
    "TiempoRespuestaMinutos",
    "PorcentajeVerde",
    "PorcentajeAmarillo",
    "Es24x7",
    "LunesJuevesActivo",
    "LunesJuevesHoraInicio",
    "LunesJuevesHoraFin",
    "ViernesActivo",
    "ViernesHoraInicio",
    "ViernesHoraFin",
    "Activo",
)
_OBSOLETAS = {"DiasHabilitados", "HoraInicio", "HoraFin"}
_VIGENTES = {
    "LunesJuevesActivo", "LunesJuevesHoraInicio", "LunesJuevesHoraFin",
    "ViernesActivo", "ViernesHoraInicio", "ViernesHoraFin",
}


def migrar_horario_sla_legacy(connection):
    """Remove obsolete schedule columns without reading or changing their data.

    The caller owns the transaction. Existing current schedule values are copied
    byte-for-byte by SQLite; missing current schedule columns are an error.
    """
    columnas = tuple(
        columna["name"]
        for columna in inspect(connection).get_columns("SlaConfig")
    )
    if not _VIGENTES.issubset(columnas):
        raise RuntimeError("SlaConfig no contiene todos los campos SLA vigentes.")
    if columnas == _COLUMNAS_FINALES:
        return False

    indexes = connection.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type='index' "
        "AND tbl_name='SlaConfig' AND sql IS NOT NULL"
    ).scalars().all()
    connection.exec_driver_sql('DROP TABLE IF EXISTS "SlaConfig_new"')
    connection.exec_driver_sql('''
        CREATE TABLE "SlaConfig_new" (
            "IdSlaConfig" INTEGER NOT NULL PRIMARY KEY,
            "IdEmpresa" INTEGER NOT NULL REFERENCES "Empresas" ("IdEmpresa"),
            "IdGrupo" INTEGER NOT NULL REFERENCES "GruposTrabajo" ("IdGrupo"),
            "IdTipoTicket" INTEGER NOT NULL REFERENCES "TiposTicket" ("IdTipoTicket"),
            "TipoSla" VARCHAR(10) NOT NULL,
            "TiempoRespuestaMinutos" INTEGER NOT NULL,
            "PorcentajeVerde" INTEGER NOT NULL DEFAULT 70,
            "PorcentajeAmarillo" INTEGER NOT NULL DEFAULT 30,
            "Es24x7" BOOLEAN NOT NULL DEFAULT 0,
            "LunesJuevesActivo" BOOLEAN NOT NULL DEFAULT 0,
            "LunesJuevesHoraInicio" VARCHAR(5) NOT NULL DEFAULT '09:00',
            "LunesJuevesHoraFin" VARCHAR(5) NOT NULL DEFAULT '18:00',
            "ViernesActivo" BOOLEAN NOT NULL DEFAULT 0,
            "ViernesHoraInicio" VARCHAR(5) NOT NULL DEFAULT '09:00',
            "ViernesHoraFin" VARCHAR(5) NOT NULL DEFAULT '18:00',
            "Activo" BOOLEAN NOT NULL DEFAULT 1,
            CONSTRAINT uq_sla_empresa_grupo_tipo UNIQUE ("IdEmpresa", "IdGrupo", "IdTipoTicket"),
            CONSTRAINT ck_sla_tipo_valido CHECK ("TipoSla" IN ('ALTO', 'MEDIO', 'BAJO')),
            CONSTRAINT ck_sla_tiempo_positivo CHECK ("TiempoRespuestaMinutos" > 0)
        )
    ''')

    existentes = set(columnas)
    faltantes_no_obsoletas = set(_COLUMNAS_FINALES) - existentes
    if faltantes_no_obsoletas:
        raise RuntimeError(
            "No se puede reconstruir SlaConfig; faltan columnas vigentes: "
            + ", ".join(sorted(faltantes_no_obsoletas))
        )
    nombres = ", ".join(f'"{nombre}"' for nombre in _COLUMNAS_FINALES)
    connection.exec_driver_sql(
        f'INSERT INTO "SlaConfig_new" ({nombres}) '
        f'SELECT {nombres} FROM "SlaConfig"'
    )
    connection.exec_driver_sql('DROP TABLE "SlaConfig"')
    connection.exec_driver_sql('ALTER TABLE "SlaConfig_new" RENAME TO "SlaConfig"')
    for index_sql in indexes:
        connection.exec_driver_sql(index_sql)
    return True
