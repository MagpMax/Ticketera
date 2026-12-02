import unittest
from datetime import datetime
from types import SimpleNamespace

from sqlalchemy import create_engine, text

from database.sla_migration import migrar_horario_sla_legacy
from routes.maintenance import _validar_horario_sla
from routes.tickets import _segundos_efectivos_sla, esta_en_horario_sla


def crear_sla(
    es_24x7=False,
    lunes_jueves_activo=False,
    lunes_jueves_inicio="09:00",
    lunes_jueves_fin="17:00",
    viernes_activo=False,
    viernes_inicio="09:00",
    viernes_fin="17:00"
):
    return SimpleNamespace(
        Es24x7=es_24x7,
        LunesJuevesActivo=lunes_jueves_activo,
        LunesJuevesHoraInicio=lunes_jueves_inicio,
        LunesJuevesHoraFin=lunes_jueves_fin,
        ViernesActivo=viernes_activo,
        ViernesHoraInicio=viernes_inicio,
        ViernesHoraFin=viernes_fin
    )


class SlaScheduleTests(unittest.TestCase):
    def test_lunes_a_jueves_y_viernes_usan_rangos_independientes(self):
        sla = crear_sla(
            lunes_jueves_activo=True,
            lunes_jueves_inicio="22:00",
            lunes_jueves_fin="02:00",
            viernes_activo=True,
            viernes_inicio="01:00",
            viernes_fin="05:00"
        )

        transcurridos = _segundos_efectivos_sla(
            datetime(2026, 11, 26, 21),
            datetime(2026, 11, 27, 6),
            sla
        )

        self.assertEqual(transcurridos, 7 * 60 * 60)
        self.assertTrue(esta_en_horario_sla(datetime(2026, 11, 27, 3), sla))

    def test_modalidad_semanal_no_cuenta_sabado_ni_domingo(self):
        sla = crear_sla(
            viernes_activo=True,
            viernes_inicio="22:00",
            viernes_fin="02:00"
        )

        transcurridos = _segundos_efectivos_sla(
            datetime(2026, 11, 27, 22),
            datetime(2026, 11, 29, 2),
            sla
        )

        self.assertEqual(transcurridos, 2 * 60 * 60)
        self.assertFalse(esta_en_horario_sla(datetime(2026, 11, 28, 0, 1), sla))
        self.assertFalse(esta_en_horario_sla(datetime(2026, 11, 29, 12), sla))

    def test_24x7_cuenta_sabado_y_domingo(self):
        sla = crear_sla(es_24x7=True)

        transcurridos = _segundos_efectivos_sla(
            datetime(2026, 11, 27, 22),
            datetime(2026, 11, 29, 2),
            sla
        )

        self.assertEqual(transcurridos, 28 * 60 * 60)
        self.assertTrue(esta_en_horario_sla(datetime(2026, 11, 28, 12), sla))

    def test_limites_de_horario_incluyen_inicio_y_excluyen_fin(self):
        sla = crear_sla(
            lunes_jueves_activo=True,
            lunes_jueves_inicio="09:00",
            lunes_jueves_fin="17:00"
        )

        self.assertTrue(esta_en_horario_sla(datetime(2026, 11, 23, 9), sla))
        self.assertFalse(esta_en_horario_sla(datetime(2026, 11, 23, 17), sla))

    def test_validacion_de_modalidades_y_rangos(self):
        self.assertTrue(_validar_horario_sla(
            False, False, "09:00", "17:00", False, "09:00", "17:00"
        ))
        self.assertTrue(_validar_horario_sla(
            True, True, "09:00", "17:00", False, "09:00", "17:00"
        ))
        self.assertTrue(_validar_horario_sla(
            False, True, "09:00", "09:00", False, "09:00", "17:00"
        ))
        self.assertTrue(_validar_horario_sla(
            False, True, "17:00", "09:00", False, "09:00", "17:00"
        ))
        self.assertTrue(_validar_horario_sla(
            False, False, "09:00", "17:00", True, "18:00", "12:00"
        ))
        self.assertEqual(_validar_horario_sla(
            False, True, "09:00", "17:00", True, "10:00", "15:00"
        ), [])

    def test_limpieza_columnas_obsoletas_preserva_horario_vigente(self):
        engine = create_engine("sqlite://")
        with engine.begin() as connection:
            connection.execute(text('CREATE TABLE "Empresas" ("IdEmpresa" INTEGER PRIMARY KEY)'))
            connection.execute(text('CREATE TABLE "GruposTrabajo" ("IdGrupo" INTEGER PRIMARY KEY)'))
            connection.execute(text('CREATE TABLE "TiposTicket" ("IdTipoTicket" INTEGER PRIMARY KEY)'))
            connection.execute(text('''
                CREATE TABLE "SlaConfig" (
                    "IdSlaConfig" INTEGER PRIMARY KEY,
                    "IdEmpresa" INTEGER NOT NULL,
                    "IdGrupo" INTEGER NOT NULL,
                    "IdTipoTicket" INTEGER NOT NULL,
                    "TipoSla" VARCHAR(10) NOT NULL,
                    "TiempoRespuestaMinutos" INTEGER NOT NULL,
                    "PorcentajeVerde" INTEGER NOT NULL DEFAULT 70,
                    "PorcentajeAmarillo" INTEGER NOT NULL DEFAULT 30,
                    "LunesJuevesActivo" BOOLEAN NOT NULL DEFAULT 0,
                    "LunesJuevesHoraInicio" VARCHAR(5) NOT NULL DEFAULT '09:00',
                    "LunesJuevesHoraFin" VARCHAR(5) NOT NULL DEFAULT '18:00',
                    "ViernesActivo" BOOLEAN NOT NULL DEFAULT 0,
                    "ViernesHoraInicio" VARCHAR(5) NOT NULL DEFAULT '09:00',
                    "ViernesHoraFin" VARCHAR(5) NOT NULL DEFAULT '18:00',
                    "Activo" BOOLEAN NOT NULL DEFAULT 1,
                    "Es24x7" BOOLEAN NOT NULL DEFAULT 0,
                    "DiasHabilitados" VARCHAR(50),
                    "HoraInicio" VARCHAR(5),
                    "HoraFin" VARCHAR(5),
                    UNIQUE ("IdEmpresa", "IdGrupo", "IdTipoTicket"),
                    CHECK ("TipoSla" IN ('ALTO', 'MEDIO', 'BAJO')),
                    CHECK ("TiempoRespuestaMinutos" > 0),
                    FOREIGN KEY ("IdEmpresa") REFERENCES "Empresas" ("IdEmpresa"),
                    FOREIGN KEY ("IdGrupo") REFERENCES "GruposTrabajo" ("IdGrupo"),
                    FOREIGN KEY ("IdTipoTicket") REFERENCES "TiposTicket" ("IdTipoTicket")
                )
            '''))
            connection.execute(text('''
                INSERT INTO "SlaConfig"
                    ("IdSlaConfig", "IdEmpresa", "IdGrupo", "IdTipoTicket",
                     "TipoSla", "TiempoRespuestaMinutos", "Activo", "Es24x7",
                     "DiasHabilitados", "HoraInicio", "HoraFin",
                     "LunesJuevesActivo", "LunesJuevesHoraInicio",
                     "LunesJuevesHoraFin", "ViernesActivo",
                     "ViernesHoraInicio", "ViernesHoraFin")
                VALUES
                    (1, 1, 2, 3, 'ALTO', 60, 1, 0, 'nonsense', '00:00', '00:01', 1, '08:11', '17:12', 1, '10:13', '19:14')
            '''))
            self.assertTrue(migrar_horario_sla_legacy(connection))
            filas = connection.execute(text('''SELECT "IdSlaConfig",
                "LunesJuevesActivo", "LunesJuevesHoraInicio", "LunesJuevesHoraFin",
                "ViernesActivo", "ViernesHoraInicio", "ViernesHoraFin"
                FROM "SlaConfig"''')).fetchall()
            self.assertFalse(migrar_horario_sla_legacy(connection))
            columnas = [r[1] for r in connection.exec_driver_sql("PRAGMA table_info('SlaConfig')")]
            self.assertEqual(columnas, ["IdSlaConfig", "IdEmpresa", "IdGrupo", "IdTipoTicket",
                "TipoSla", "TiempoRespuestaMinutos", "PorcentajeVerde", "PorcentajeAmarillo",
                "Es24x7", "LunesJuevesActivo", "LunesJuevesHoraInicio", "LunesJuevesHoraFin",
                "ViernesActivo", "ViernesHoraInicio", "ViernesHoraFin", "Activo"])
            self.assertEqual(tuple(filas[0]), (1, 1, "08:11", "17:12", 1, "10:13", "19:14"))
            self.assertEqual(connection.exec_driver_sql("PRAGMA foreign_key_list('SlaConfig')").fetchall().__len__(), 3)
            self.assertEqual(connection.exec_driver_sql("PRAGMA index_list('SlaConfig')").fetchall().__len__(), 1)
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
