from flask import Flask
from flask_login import LoginManager
from sqlalchemy import inspect, text

from auth.routes import auth_bp
from config import Config
from database.sla_migration import migrar_horario_sla_legacy
from models import db
from models.company import Empresa
from models.role import Perfil
from models.sla import SlaConfig
from models.tipo_ticket import TipoTicket
from models.ticket_historial import TicketHistorialEstado
from models.user import User
from models.work_group import GrupoTrabajo
from routes.home import home_bp
from routes.maintenance import maintenance_bp
from routes.estadisticas import estadisticas_bp
from routes.tickets import ticket_bp

app = Flask(__name__)
app.config.from_object(Config)
db.init_app(app)

login_manager = LoginManager()
login_manager.init_app(app)


@login_manager.user_loader
def load_user(user_id):
    user = db.session.get(User, int(user_id))
    return user if user and user.Activo is not False else None


app.register_blueprint(auth_bp)
app.register_blueprint(home_bp)
app.register_blueprint(ticket_bp)
app.register_blueprint(maintenance_bp)
app.register_blueprint(estadisticas_bp)

with app.app_context():
    db.create_all()
    columnas_usuario = {
        columna["name"]
        for columna in inspect(db.engine).get_columns("Usuarios")
    }
    if "IdPerfil" not in columnas_usuario:
        db.session.execute(text(
            'ALTER TABLE "Usuarios" ADD COLUMN "IdPerfil" '
            'INTEGER REFERENCES "Perfiles" ("IdPerfil")'
        ))
    if "IdEmpresa" not in columnas_usuario:
        db.session.execute(text(
            'ALTER TABLE "Usuarios" ADD COLUMN "IdEmpresa" '
            'INTEGER REFERENCES "Empresas" ("IdEmpresa")'
        ))
    if "IdGrupo" not in columnas_usuario:
        db.session.execute(text(
            'ALTER TABLE "Usuarios" ADD COLUMN "IdGrupo" '
            'INTEGER REFERENCES "GruposTrabajo" ("IdGrupo")'
        ))
    if "totp_secret" not in columnas_usuario:
        db.session.execute(text(
            'ALTER TABLE "Usuarios" ADD COLUMN "totp_secret" TEXT'
        ))
    if "totp_verificado" not in columnas_usuario:
        db.session.execute(text(
            'ALTER TABLE "Usuarios" ADD COLUMN "totp_verificado" '
            'BOOLEAN NOT NULL DEFAULT 0'
        ))
    if "MostrarEnListas" not in columnas_usuario:
        db.session.execute(text(
            'ALTER TABLE "Usuarios" ADD COLUMN "MostrarEnListas" '
            'BOOLEAN NOT NULL DEFAULT 1'
        ))

    if not TipoTicket.query.first():
        db.session.add_all([
            TipoTicket(NombreTipo="Incidente"),
            TipoTicket(NombreTipo="Requerimiento"),
            TipoTicket(NombreTipo="Warnings")
        ])
    db.session.flush()

    columnas_ticket = {
        columna["name"]
        for columna in inspect(db.engine).get_columns("Tickets")
    }
    if "IdTipoTicket" not in columnas_ticket:
        db.session.execute(text(
            'ALTER TABLE "Tickets" ADD COLUMN "IdTipoTicket" '
            'INTEGER REFERENCES "TiposTicket" ("IdTipoTicket")'
        ))
    if "IdSlaConfig" not in columnas_ticket:
        db.session.execute(text(
            'ALTER TABLE "Tickets" ADD COLUMN "IdSlaConfig" '
            'INTEGER REFERENCES "SlaConfig" ("IdSlaConfig")'
        ))
    if "TipoSla" not in columnas_ticket:
        db.session.execute(text(
            'ALTER TABLE "Tickets" ADD COLUMN "TipoSla" VARCHAR(10)'
        ))
    if "TiempoRespuestaMinutos" not in columnas_ticket:
        db.session.execute(text(
            'ALTER TABLE "Tickets" ADD COLUMN "TiempoRespuestaMinutos" INTEGER'
        ))
    if "FechaEnProgreso" not in columnas_ticket:
        db.session.execute(text(
            'ALTER TABLE "Tickets" ADD COLUMN "FechaEnProgreso" DATETIME'
        ))
    if "AvisoSlaEnviado" not in columnas_ticket:
        db.session.execute(text(
            'ALTER TABLE "Tickets" ADD COLUMN "AvisoSlaEnviado" '
            'BOOLEAN NOT NULL DEFAULT 0'
        ))

    tipo_predeterminado = TipoTicket.query.filter_by(
        NombreTipo="Incidente"
    ).first() or TipoTicket.query.order_by(TipoTicket.IdTipoTicket).first()
    if tipo_predeterminado is None:
        raise RuntimeError("No hay tipos de ticket para asignar a tickets existentes.")
    db.session.execute(
        text(
            'UPDATE "Tickets" SET "IdTipoTicket" = :tipo_id '
            'WHERE "IdTipoTicket" IS NULL'
        ),
        {"tipo_id": tipo_predeterminado.IdTipoTicket}
    )

    if not Perfil.query.filter_by(NombrePerfil="Administrador").first():
        db.session.add(Perfil(
            NombrePerfil="Administrador",
            EsAdministrador=True
        ))
    if not Perfil.query.filter_by(NombrePerfil="Colaborador").first():
        db.session.add(Perfil(
            NombrePerfil="Colaborador",
            EsAdministrador=False
        ))
    if not Perfil.query.filter_by(NombrePerfil="Cliente").first():
        db.session.add(Perfil(
            NombrePerfil="Cliente",
            EsAdministrador=False
        ))
    db.session.commit()

    # Actualizar tablas SLA de SQLite heredadas sin descartar las filas existentes.
    # Las configuraciones heredadas heredan el tipo de ticket predeterminado.

    sla_columns = {
        columna["name"]
        for columna in inspect(db.engine).get_columns("SlaConfig")
    }
    sla_uniques = inspect(db.engine).get_unique_constraints("SlaConfig")
    legacy_sla_schema = (
        "IdTipoTicket" not in sla_columns
        or not any(set(constraint.get("column_names") or []) == {
            "IdEmpresa", "IdGrupo", "IdTipoTicket"
        } for constraint in sla_uniques)
    )
    if legacy_sla_schema:
        raw_connection = db.engine.raw_connection()
        try:
            raw_connection.execute("PRAGMA foreign_keys=OFF")
            cursor = raw_connection.cursor()
            cursor.execute("BEGIN")
            cursor.execute('''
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
                    "DiasHabilitados" VARCHAR(50) NOT NULL DEFAULT '0,1,2,3,4',
                    "HoraInicio" VARCHAR(5) NOT NULL DEFAULT '09:00',
                    "HoraFin" VARCHAR(5) NOT NULL DEFAULT '18:00',
                    "Activo" BOOLEAN NOT NULL DEFAULT 1,
                    CONSTRAINT uq_sla_empresa_grupo_tipo UNIQUE ("IdEmpresa", "IdGrupo", "IdTipoTicket"),
                    CONSTRAINT ck_sla_tipo_valido CHECK ("TipoSla" IN ('ALTO', 'MEDIO', 'BAJO')),
                    CONSTRAINT ck_sla_tiempo_positivo CHECK ("TiempoRespuestaMinutos" > 0)
                )
            ''')
            porcentaje_verde = (
                '"PorcentajeVerde"'
                if "PorcentajeVerde" in sla_columns else "70"
            )
            porcentaje_amarillo = (
                '"PorcentajeAmarillo"'
                if "PorcentajeAmarillo" in sla_columns else "30"
            )
            es_24x7 = '"Es24x7"' if "Es24x7" in sla_columns else "0"
            dias_habilitados = (
                '"DiasHabilitados"'
                if "DiasHabilitados" in sla_columns else "'0,1,2,3,4'"
            )
            hora_inicio = (
                '"HoraInicio"' if "HoraInicio" in sla_columns else "'09:00'"
            )
            hora_fin = (
                '"HoraFin"' if "HoraFin" in sla_columns else "'18:00'"
            )
            if "IdTipoTicket" in sla_columns:
                filas_sla = cursor.execute(f'''SELECT "IdSlaConfig", "IdEmpresa", "IdGrupo", "IdTipoTicket", "TipoSla", "TiempoRespuestaMinutos", "Activo", {porcentaje_verde}, {porcentaje_amarillo}, {es_24x7}, {dias_habilitados}, {hora_inicio}, {hora_fin} FROM "SlaConfig"''').fetchall()
            else:
                filas_sla = cursor.execute(f'''SELECT "IdSlaConfig", "IdEmpresa", "IdGrupo", ?, "TipoSla", "TiempoRespuestaMinutos", "Activo", {porcentaje_verde}, {porcentaje_amarillo}, {es_24x7}, {dias_habilitados}, {hora_inicio}, {hora_fin} FROM "SlaConfig"''',
                    (tipo_predeterminado.IdTipoTicket,)).fetchall()
            prioridad_sla = {"ALTO": 0, "MEDIO": 1, "BAJO": 2}
            configuraciones_por_clave = {}
            for fila in filas_sla:
                clave = (fila[1], fila[2], fila[3])
                actual = configuraciones_por_clave.get(clave)
                if actual is None or (
                    prioridad_sla.get(fila[4], 99), fila[0]
                ) < (prioridad_sla.get(actual[4], 99), actual[0]):
                    configuraciones_por_clave[clave] = fila
            ids_conservados = {fila[0] for fila in configuraciones_por_clave.values()}
            ganadores_por_id = {
                fila[0]: configuraciones_por_clave[(fila[1], fila[2], fila[3])][0]
                for fila in filas_sla
            }
            configuracion_por_id = {fila[0]: fila for fila in filas_sla}
            for id_perdedor, id_ganador in ganadores_por_id.items():
                if id_perdedor in ids_conservados:
                    continue
                perdedora = configuracion_por_id[id_perdedor]
                cursor.execute('''UPDATE "Tickets"
                    SET "TipoSla" = COALESCE("TipoSla", ?),
                        "TiempoRespuestaMinutos" = COALESCE("TiempoRespuestaMinutos", ?),
                        "IdSlaConfig" = ?
                    WHERE "IdSlaConfig" = ?''',
                    (perdedora[4], perdedora[5], id_ganador, id_perdedor))
            cursor.executemany('''INSERT INTO "SlaConfig_new"
                ("IdSlaConfig", "IdEmpresa", "IdGrupo", "IdTipoTicket", "TipoSla", "TiempoRespuestaMinutos", "Activo", "PorcentajeVerde", "PorcentajeAmarillo", "Es24x7", "DiasHabilitados", "HoraInicio", "HoraFin")
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''', list(configuraciones_por_clave.values()))
            cursor.execute('DROP TABLE "SlaConfig"')
            cursor.execute('ALTER TABLE "SlaConfig_new" RENAME TO "SlaConfig"')
            raw_connection.commit()
        except Exception:
            raw_connection.rollback()
            raise
        finally:
            raw_connection.close()

    columnas_sla = {
        columna["name"]
        for columna in inspect(db.engine).get_columns("SlaConfig")
    }
    if "PorcentajeVerde" not in columnas_sla:
        db.session.execute(text(
            'ALTER TABLE "SlaConfig" ADD COLUMN "PorcentajeVerde" '
            'INTEGER NOT NULL DEFAULT 70'
        ))
    if "PorcentajeAmarillo" not in columnas_sla:
        db.session.execute(text(
            'ALTER TABLE "SlaConfig" ADD COLUMN "PorcentajeAmarillo" '
            'INTEGER NOT NULL DEFAULT 30'
        ))
    if "Es24x7" not in columnas_sla:
        db.session.execute(text(
            'ALTER TABLE "SlaConfig" ADD COLUMN "Es24x7" '
            'BOOLEAN NOT NULL DEFAULT 0'
        ))
    if "DiasHabilitados" not in columnas_sla:
        db.session.execute(text(
            'ALTER TABLE "SlaConfig" ADD COLUMN "DiasHabilitados" '
            'VARCHAR(50) NOT NULL DEFAULT \'0,1,2,3,4\''
        ))
    if "HoraInicio" not in columnas_sla:
        db.session.execute(text(
            'ALTER TABLE "SlaConfig" ADD COLUMN "HoraInicio" '
            'VARCHAR(5) NOT NULL DEFAULT \'09:00\''
        ))
    if "HoraFin" not in columnas_sla:
        db.session.execute(text(
            'ALTER TABLE "SlaConfig" ADD COLUMN "HoraFin" '
            'VARCHAR(5) NOT NULL DEFAULT \'18:00\''
        ))
    db.session.commit()

    with db.engine.begin() as connection:
        migrar_horario_sla_legacy(connection)


if __name__ == "__main__":
    app.run(debug=True)
