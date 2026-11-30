import re
import unittest
from pathlib import Path

from flask import Flask
from flask_login import LoginManager

from models import db
from models.company import Empresa
from models.role import Perfil
from models.user import User
from models.work_group import GrupoTrabajo
from routes.estadisticas import estadisticas_bp
from routes.maintenance import maintenance_bp
from routes.tickets import ticket_bp


ROOT = Path(__file__).resolve().parents[1]


class UserVisibilityTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(
            __name__,
            template_folder=str(ROOT / "templates"),
            static_folder=str(ROOT / "static")
        )
        self.app.config.update(
            SECRET_KEY="user-visibility-test",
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
        self.app.register_blueprint(maintenance_bp)
        self.app.register_blueprint(estadisticas_bp)
        self.app.add_url_rule(
            "/test-logout",
            endpoint="auth.logout",
            view_func=lambda: ""
        )

        with self.app.app_context():
            db.create_all()
            self.admin_profile = Perfil(
                NombrePerfil="Administrador",
                EsAdministrador=True
            )
            self.user_profile = Perfil(
                NombrePerfil="Colaborador",
                EsAdministrador=False
            )
            self.client_profile = Perfil(
                NombrePerfil="Cliente",
                EsAdministrador=False
            )
            self.company = Empresa(NombreEmpresa="Empresa de prueba")
            self.other_company = Empresa(NombreEmpresa="Otra empresa")
            self.group = GrupoTrabajo(NombreGrupo="Grupo de prueba")
            self.company.grupos.append(self.group)
            self.other_company.grupos.append(self.group)
            self.admin = User(
                Usuario="admin",
                NombreCompleto="Administrador",
                Correo="admin@example.com",
                perfil=self.admin_profile,
                empresa=self.company,
                grupo=self.group
            )
            self.client_user = User(
                Usuario="cliente",
                NombreCompleto="Cliente",
                Correo="cliente@example.com",
                perfil=self.client_profile,
                empresa=self.company,
                grupo=self.group
            )
            self.visible_user = User(
                Usuario="visible",
                NombreCompleto="Usuario visible",
                Correo="visible@example.com",
                perfil=self.user_profile,
                empresa=self.company,
                grupo=self.group,
                MostrarEnListas=True
            )
            self.hidden_user = User(
                Usuario="oculto",
                NombreCompleto="Usuario oculto",
                Correo="oculto@example.com",
                perfil=self.user_profile,
                empresa=self.company,
                grupo=self.group,
                MostrarEnListas=False
            )
            self.other_company_user = User(
                Usuario="otra_empresa",
                NombreCompleto="Usuario de otra empresa",
                Correo="otra_empresa@example.com",
                perfil=self.user_profile,
                empresa=self.other_company,
                grupo=self.group,
                MostrarEnListas=True
            )
            db.session.add_all([
                self.admin_profile,
                self.user_profile,
                self.client_profile,
                self.company,
                self.other_company,
                self.group,
                self.admin,
                self.client_user,
                self.visible_user,
                self.hidden_user,
                self.other_company_user
            ])
            db.session.commit()
            self.admin_id = self.admin.IdUsuario
            self.client_id = self.client_user.IdUsuario
            self.company_id = self.company.IdEmpresa
            self.other_company_id = self.other_company.IdEmpresa
            self.profile_id = self.user_profile.IdPerfil
            self.group_id = self.group.IdGrupo
            self.visible_id = self.visible_user.IdUsuario
            self.hidden_id = self.hidden_user.IdUsuario
            self.other_company_user_id = self.other_company_user.IdUsuario

        self.client = self.app.test_client()
        self._iniciar_sesion(self.admin_id)

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()

    def _iniciar_sesion(self, user_id):
        with self.client.session_transaction() as session:
            session["_user_id"] = str(user_id)
            session["_fresh"] = True

    @staticmethod
    def _checkbox_checked(response, checkbox_id):
        return re.search(
            rb'<input(?=[^>]*\bid="' + checkbox_id.encode("ascii")
            + rb'")(?=[^>]*\bchecked)[^>]*>',
            response.data
        ) is not None

    @staticmethod
    def _user_option(response, user_id):
        return re.search(
            rb'<option\s+value="' + str(user_id).encode("ascii")
            + rb'"[^>]*>',
            response.data
        )

    def test_crear_y_editar_usuario_guarda_mostrar_en_listas(self):
        formulario_nuevo = self.client.get("/mantenimientos/usuarios/nuevo")
        self.assertEqual(formulario_nuevo.status_code, 200)
        self.assertTrue(
            self._checkbox_checked(formulario_nuevo, "mostrar_en_listas")
        )

        creado = self.client.post(
            "/mantenimientos/usuarios/nuevo",
            data={
                "usuario": "nuevo",
                "nombre": "Usuario nuevo",
                "correo": "nuevo@example.com",
                "perfil_id": str(self.profile_id),
                "empresa_id": str(self.company_id),
                "grupo_id": str(self.group_id),
                "password": "contrasena-segura",
                "activo": "on"
            }
        )
        self.assertEqual(creado.status_code, 302)

        with self.app.app_context():
            user = User.query.filter_by(Usuario="nuevo").one()
            user_id = user.IdUsuario
            self.assertFalse(user.MostrarEnListas)

        formulario_edicion = self.client.get(
            f"/mantenimientos/usuarios/{user_id}/editar"
        )
        self.assertEqual(formulario_edicion.status_code, 200)
        self.assertFalse(
            self._checkbox_checked(formulario_edicion, "mostrar_en_listas")
        )

        actualizado = self.client.post(
            f"/mantenimientos/usuarios/{user_id}/editar",
            data={
                "usuario": "nuevo",
                "nombre": "Usuario nuevo",
                "correo": "nuevo@example.com",
                "perfil_id": str(self.profile_id),
                "empresa_id": str(self.company_id),
                "grupo_id": str(self.group_id),
                "activo": "on",
                "mostrar_en_listas": "on"
            }
        )
        self.assertEqual(actualizado.status_code, 302)

        with self.app.app_context():
            user = db.session.get(User, user_id)
            self.assertTrue(user.MostrarEnListas)

        listado = self.client.get("/mantenimientos/usuarios")
        self.assertEqual(listado.status_code, 200)
        self.assertNotIn(b"Mostrar en listas", listado.data)

    def test_selectores_solo_incluyen_usuarios_habilitados(self):
        for user_id in (self.admin_id, self.client_id):
            self._iniciar_sesion(user_id)
            for path, company_select, user_select in (
                ("/tickets", b'id="empresa_id"', b'id="usuario_id"'),
                (
                    "/tickets/gestion",
                    b'id="gestion_empresa_id"',
                    b'id="gestion_usuario_id"'
                )
            ):
                tickets = self.client.get(path)
                self.assertEqual(tickets.status_code, 200)
                self.assertIn(b"visible", tickets.data)
                self.assertNotIn(b"oculto", tickets.data)

                if user_id == self.admin_id:
                    self.assertIn(b"otra_empresa", tickets.data)
                    opcion_otra_empresa = self._user_option(
                        tickets,
                        self.other_company_user_id
                    )
                    self.assertIsNotNone(opcion_otra_empresa)
                    self.assertNotIn(b"hidden", opcion_otra_empresa.group())
                    self.assertIn(company_select, tickets.data)
                    self.assertIn(user_select, tickets.data)
                    self.assertIn(b'data-user-select-id=', tickets.data)
                    self.assertIn(
                        f'data-empresa-id="{self.company_id}"'.encode(),
                        tickets.data
                    )
                    self.assertIn(
                        f'data-empresa-id="{self.other_company_id}"'.encode(),
                        tickets.data
                    )
                    self.assertIn(b"ticket_user_filter.js", tickets.data)
                    filtrados = self.client.get(
                        path,
                        query_string={"empresa_id": self.company_id}
                    )
                    self.assertEqual(filtrados.status_code, 200)
                    self.assertIn(
                        f'value="{self.company_id}"'.encode(),
                        filtrados.data
                    )
                    opcion_otra_empresa = self._user_option(
                        filtrados,
                        self.other_company_user_id
                    )
                    self.assertIsNotNone(opcion_otra_empresa)
                    self.assertIn(b"hidden", opcion_otra_empresa.group())
                    opcion_misma_empresa = self._user_option(
                        filtrados,
                        self.visible_id
                    )
                    self.assertIsNotNone(opcion_misma_empresa)
                    self.assertNotIn(b"hidden", opcion_misma_empresa.group())
                else:
                    self.assertNotIn(b"otra_empresa", tickets.data)
                    self.assertNotIn(company_select, tickets.data)
                    self.assertNotIn(b'data-user-select-id=', tickets.data)

            usuarios = self.client.get(
                f"/estadisticas/api/usuarios?empresa_id={self.company_id}"
            )
            self.assertEqual(usuarios.status_code, 200)
            nombres = {usuario["id"] for usuario in usuarios.json}
            self.assertIn(self.visible_id, nombres)
            self.assertNotIn(self.hidden_id, nombres)


if __name__ == "__main__":
    unittest.main()
