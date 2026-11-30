import unittest
from datetime import datetime
from pathlib import Path

from flask import Flask
from flask_login import LoginManager

from models import db
from models.company import Empresa
from models.role import Perfil
from models.tipo_ticket import TipoTicket
from models.ticket import Ticket
from models.ticket_historial import TicketHistorialEstado
from models.user import User
from models.work_group import GrupoTrabajo
from routes.tickets import ticket_bp


ROOT = Path(__file__).resolve().parents[1]


class TicketClosureTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(
            __name__,
            template_folder=str(ROOT / "templates"),
            static_folder=str(ROOT / "static")
        )
        self.app.config.update(
            SECRET_KEY="ticket-test",
            SQLALCHEMY_DATABASE_URI="sqlite://",
            SQLALCHEMY_TRACK_MODIFICATIONS=False
        )
        db.init_app(self.app)

        login_manager = LoginManager()
        login_manager.init_app(self.app)
        login_manager.user_loader(
            lambda user_id: db.session.get(User, int(user_id))
        )
        self.app.register_blueprint(ticket_bp)

        with self.app.app_context():
            db.create_all()
            perfil = Perfil(
                NombrePerfil="Colaborador",
                EsAdministrador=False
            )
            tipo = TipoTicket(NombreTipo="Requerimiento")
            usuario = User(
                Usuario="colaborador",
                NombreCompleto="Usuario de prueba",
                perfil=perfil
            )
            db.session.add_all([perfil, tipo, usuario])
            db.session.flush()
            self.tipo_id = tipo.IdTipoTicket
            self.usuario_id = usuario.IdUsuario
            self.ticket_id = self._crear_ticket(usuario.IdUsuario, tipo.IdTipoTicket)
            self.assertIn(Empresa.__tablename__, db.metadata.tables)
            self.assertIn(GrupoTrabajo.__tablename__, db.metadata.tables)
            db.session.commit()

        self.app.add_url_rule(
            "/test-logout",
            endpoint="auth.logout",
            view_func=lambda: ""
        )
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session["_user_id"] = str(self.usuario_id)
            session["_fresh"] = True

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()

    @staticmethod
    def _crear_ticket(usuario_id, tipo_id, total_hh=None):
        ticket = Ticket(
            FechaApertura=datetime.now(),
            Titulo="Ticket de prueba",
            Descripcion="Descripción de prueba",
            TotalHH=total_hh,
            Estado="Abierto",
            IdTipoTicket=tipo_id,
            UsuarioCreacion=usuario_id
        )
        db.session.add(ticket)
        db.session.flush()
        return ticket.IdTicket

    def test_creacion_individual_y_masiva_usan_abierto_y_hh_opcional(self):
        fecha = datetime.now().strftime("%Y-%m-%d")
        formulario = self.client.get("/ticket/nuevo")
        self.assertEqual(formulario.status_code, 200)
        self.assertIn(b'<option value="Abierto"\n                            selected>', formulario.data)
        self.assertNotIn(b'id="modalCierreTicket"', formulario.data)
        self.assertIn(b'id="campoResolucionCierre"', formulario.data)

        individual = self.client.post("/ticket/guardar", data={
            "fecha_apertura": fecha,
            "titulo": "Individual",
            "descripcion": "Sin horas ingresadas",
            "tipo_ticket": "Requerimiento"
        })
        self.assertEqual(individual.status_code, 302)

        masivo = self.client.post(
            "/tickets/guardar-masivo",
            json={"tickets": [{
                "fecha_apertura": fecha,
                "titulo": "Masivo",
                "descripcion": "Sin horas ingresadas",
                "tipo_ticket": "Requerimiento"
            }]}
        )
        self.assertEqual(masivo.status_code, 200)

        with self.app.app_context():
            creados = Ticket.query.filter(
                Ticket.Titulo.in_(["Individual", "Masivo"])
            ).order_by(Ticket.Titulo).all()
            self.assertEqual(len(creados), 2)
            self.assertTrue(all(ticket.Estado == "Abierto" for ticket in creados))
            self.assertTrue(all(ticket.TotalHH is None for ticket in creados))

    def test_cierre_desde_creacion_valida_al_enviar(self):
        fecha = datetime.now().strftime("%Y-%m-%d")
        campos = {
            "fecha_apertura": fecha,
            "fecha_cierre": fecha,
            "titulo": "Nuevo ticket cerrado",
            "descripcion": "Descripción de prueba",
            "tipo_ticket": "Requerimiento",
            "estado": "Cerrado",
            "total_hh": ""
        }

        sin_datos = self.client.post("/ticket/guardar", data=campos)
        self.assertEqual(sin_datos.status_code, 400)
        self.assertIn(b"Total HH es obligatorio", sin_datos.data)
        self.assertIn(b"resoluci", sin_datos.data)

        campos["total_hh"] = "2"
        campos["observacion_cierre"] = "Resolución del ticket nuevo"
        respuesta = self.client.post("/ticket/guardar", data=campos)
        self.assertEqual(respuesta.status_code, 302)

        with self.app.app_context():
            ticket = Ticket.query.filter_by(
                Titulo="Nuevo ticket cerrado"
            ).one()
            historial = TicketHistorialEstado.query.filter_by(
                IdTicket=ticket.IdTicket,
                EstadoNuevo="Cerrado"
            ).one()
            self.assertEqual(ticket.Estado, "Cerrado")
            self.assertEqual(str(ticket.TotalHH), "2.00")
            self.assertEqual(
                historial.Observacion,
                "Resolución del ticket nuevo"
            )

    def test_cierre_kanban_exige_horas_y_resolucion_y_guarda_historial(self):
        sin_datos = self.client.post(
            f"/ticket/{self.ticket_id}/estado",
            json={"estado": "Cerrado"}
        )
        self.assertEqual(sin_datos.status_code, 400)
        self.assertIn("Total HH", sin_datos.json["mensaje"])
        self.assertIn("resolución", sin_datos.json["mensaje"])

        sin_resolucion = self.client.post(
            f"/ticket/{self.ticket_id}/estado",
            json={"estado": "Cerrado", "total_hh": "1.5"}
        )
        self.assertEqual(sin_resolucion.status_code, 400)

        respuesta = self.client.post(
            f"/ticket/{self.ticket_id}/estado",
            json={
                "estado": "Cerrado",
                "total_hh": "1.5",
                "observacion_cierre": "Implementación terminada"
            }
        )
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.json["total_hh"], "1.50")

        with self.app.app_context():
            ticket = db.session.get(Ticket, self.ticket_id)
            historial = TicketHistorialEstado.query.filter_by(
                IdTicket=self.ticket_id,
                EstadoNuevo="Cerrado"
            ).one()
            self.assertEqual(ticket.Estado, "Cerrado")
            self.assertEqual(str(ticket.TotalHH), "1.50")
            self.assertEqual(
                historial.Observacion,
                "Implementación terminada"
            )

    def test_cierre_kanban_reutiliza_horas_ya_ingresadas(self):
        with self.app.app_context():
            ticket = db.session.get(Ticket, self.ticket_id)
            ticket.TotalHH = 3
            db.session.commit()

        respuesta = self.client.post(
            f"/ticket/{self.ticket_id}/estado",
            json={
                "estado": "Cerrado",
                "observacion_cierre": "Trabajo verificado"
            }
        )
        self.assertEqual(respuesta.status_code, 200)

        with self.app.app_context():
            ticket = db.session.get(Ticket, self.ticket_id)
            self.assertEqual(str(ticket.TotalHH), "3.00")

    def test_cierre_desde_edicion_exige_resolucion_y_guarda_observacion(self):
        fecha = datetime.now().strftime("%Y-%m-%d")
        formulario = self.client.get(
            f"/ticket/{self.ticket_id}/editar"
        )
        self.assertEqual(formulario.status_code, 200)
        self.assertNotIn(b'id="modalCierreTicket"', formulario.data)
        self.assertIn(b'id="campoResolucionCierre"', formulario.data)

        campos = {
            "fecha_apertura": fecha,
            "fecha_cierre": fecha,
            "titulo": "Ticket de prueba",
            "descripcion": "Descripción de prueba",
            "tipo_ticket": "Requerimiento",
            "estado": "Cerrado",
            "total_hh": ""
        }
        sin_datos = self.client.post(
            f"/ticket/guardar/{self.ticket_id}",
            data=campos
        )
        self.assertEqual(sin_datos.status_code, 400)
        self.assertIn(b"Total HH es obligatorio", sin_datos.data)
        self.assertIn(b"resoluci", sin_datos.data)

        campos["total_hh"] = "2"
        campos["observacion_cierre"] = "Validación completada"
        respuesta = self.client.post(
            f"/ticket/guardar/{self.ticket_id}",
            data=campos
        )
        self.assertEqual(respuesta.status_code, 302)

        with self.app.app_context():
            ticket = db.session.get(Ticket, self.ticket_id)
            historial = TicketHistorialEstado.query.filter_by(
                IdTicket=self.ticket_id,
                EstadoNuevo="Cerrado"
            ).one()
            self.assertEqual(ticket.Estado, "Cerrado")
            self.assertEqual(str(ticket.TotalHH), "2.00")
            self.assertEqual(
                historial.Observacion,
                "Validación completada"
            )

    def test_plantillas_ticket_compilan(self):
        with self.app.app_context():
            self.app.jinja_env.get_template("tickets/nuevo_ticket.html")
            self.app.jinja_env.get_template("tickets/gestion_tickets.html")


if __name__ == "__main__":
    unittest.main()
