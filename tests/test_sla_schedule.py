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

    def test_migracion_legacy_y_repeticion_idempotente(self):
        engine = create_engine("sqlite://")
        with engine.begin() as connection:
            connection.execute(text('''
                CREATE TABLE "SlaConfig" (
                    "IdSlaConfig" INTEGER PRIMARY KEY,
                    "Activo" BOOLEAN NOT NULL DEFAULT 1,
                    "Es24x7" BOOLEAN NOT NULL DEFAULT 0,
                    "DiasHabilitados" VARCHAR(50),
                    "HoraInicio" VARCHAR(5),
                    "HoraFin" VARCHAR(5)
                )
            '''))
            connection.execute(text('''
                INSERT INTO "SlaConfig"
                    ("IdSlaConfig", "Activo", "Es24x7", "DiasHabilitados",
                     "HoraInicio", "HoraFin")
                VALUES
                    (1, 1, 0, '0,1,2,4', '09:00', '20:00'),
                    (2, 1, 0, '5,6', '10:00', '16:00'),
                    (3, 1, 1, '0,1,2,3,4', '08:00', '18:00')
            '''))
            self.assertTrue(migrar_horario_sla_legacy(connection))
            filas = connection.execute(text(
                '''SELECT "IdSlaConfig", "Activo", "Es24x7",
                          "LunesJuevesActivo", "LunesJuevesHoraInicio",
                          "LunesJuevesHoraFin", "ViernesActivo",
                          "ViernesHoraInicio", "ViernesHoraFin"
                   FROM "SlaConfig" ORDER BY "IdSlaConfig"'''
            )).fetchall()
            self.assertFalse(migrar_horario_sla_legacy(connection))

        self.assertEqual(
            tuple(filas[0]),
            (1, 1, 0, 1, "09:00", "20:00", 1, "09:00", "20:00")
        )
        self.assertEqual(
            tuple(filas[1]),
            (2, 0, 0, 0, "10:00", "16:00", 0, "10:00", "16:00")
        )
        self.assertEqual(
            tuple(filas[2]),
            (3, 1, 1, 0, "08:00", "18:00", 0, "08:00", "18:00")
        )
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
