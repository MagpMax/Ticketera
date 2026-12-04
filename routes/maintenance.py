from functools import wraps
from datetime import datetime
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree
from flask import send_file, abort
from io import BytesIO


import bcrypt
from flask import (
    Blueprint,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for
)
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError
from sqlalchemy.exc import SQLAlchemyError

from models import db
from models.company import Empresa
from models.role import Perfil
from models.sla import SlaConfig, TIPOS_SLA, TIPOS_SLA_VALIDOS
from models.ticket import Ticket
from models.tipo_ticket import TipoTicket
from models.user import User
from models.work_group import GrupoTrabajo


maintenance_bp = Blueprint(
    "maintenance",
    __name__,
    url_prefix="/mantenimientos"
)

MAX_LOGO_SIZE = 5 * 1024 * 1024
LOGO_MIME_TYPES = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "svg": "image/svg+xml",
    "pdf": "application/pdf"
}


def _leer_logo(archivo):
    extension = archivo.filename.rsplit(".", 1)[-1].lower()
    if extension not in LOGO_MIME_TYPES:
        raise ValueError("El logo debe ser JPG, PNG, SVG o PDF.")

    contenido = archivo.stream.read(MAX_LOGO_SIZE + 1)
    if len(contenido) > MAX_LOGO_SIZE:
        raise ValueError("El logo no puede superar los 5 MB.")

    formato_valido = {
        "jpg": contenido.startswith(b"\xff\xd8\xff"),
        "jpeg": contenido.startswith(b"\xff\xd8\xff"),
        "png": contenido.startswith(b"\x89PNG\r\n\x1a\n"),
        "pdf": contenido.startswith(b"%PDF-")
    }
    if extension == "svg":
        try:
            raiz = ElementTree.fromstring(contenido)
        except ElementTree.ParseError:
            raise ValueError("El archivo seleccionado no es un SVG v├ílido.")
        if raiz.tag.rsplit("}", 1)[-1].lower() != "svg":
            raise ValueError("El archivo seleccionado no es un SVG v├ílido.")
    elif not formato_valido[extension]:
        raise ValueError("El contenido no coincide con el formato del logo.")

    return contenido, LOGO_MIME_TYPES[extension]


def _resumen_horario_sla(configuracion):
    if configuracion.Es24x7:
        return "24├ù7"

    rangos = []
    if configuracion.LunesJuevesActivo:
        rangos.append(
            "LunÔÇôJue "
            f"{configuracion.LunesJuevesHoraInicio}ÔÇô"
            f"{configuracion.LunesJuevesHoraFin}"
        )
    if configuracion.ViernesActivo:
        rangos.append(
            f"Vie {configuracion.ViernesHoraInicio}ÔÇô"
            f"{configuracion.ViernesHoraFin}"
        )
    return " ┬À ".join(rangos) or "Sin horario"


def _hora_sla_valida(valor):
    try:
        return (
            len(valor) == 5
            and datetime.strptime(valor, "%H:%M").strftime("%H:%M") == valor
        )
    except ValueError:
        return False


def _validar_horario_sla(
    es_24x7,
    lunes_jueves_activo,
    lunes_jueves_hora_inicio,
    lunes_jueves_hora_fin,
    viernes_activo,
    viernes_hora_inicio,
    viernes_hora_fin
):
    errores = []
    if es_24x7 and (lunes_jueves_activo or viernes_activo):
        errores.append(
            "El SLA 24├ù7 no se puede combinar con rangos semanales."
        )
    if not es_24x7 and not (lunes_jueves_activo or viernes_activo):
        errores.append("Selecciona 24├ù7, lunes a jueves o viernes.")

    rangos = (
        (
            lunes_jueves_activo,
            lunes_jueves_hora_inicio,
            lunes_jueves_hora_fin,
            "Ingresa horas v├ílidas para el rango de lunes a jueves.",
            "La hora Desde de lunes a jueves debe ser anterior a Hasta."
        ),
        (
            viernes_activo,
            viernes_hora_inicio,
            viernes_hora_fin,
            "Ingresa horas v├ílidas para el rango del viernes.",
            "La hora Desde del viernes debe ser anterior a Hasta."
        )
    )
    for activo, inicio, fin, error_formato, error_iguales in rangos:
        if not activo:
            continue
        if not _hora_sla_valida(inicio) or not _hora_sla_valida(fin):
            errores.append(error_formato)
        elif inicio >= fin:
            errores.append(error_iguales)
    return errores


def admin_required(view):
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if not current_user.EsAdministrador:
            abort(403)
        return view(*args, **kwargs)

    return wrapped_view


def _is_duplicate(model, field, value, item_id=None):
    query = model.query.filter(field == value)
    if item_id is not None:
        primary_key = next(iter(model.__table__.primary_key.columns))
        query = query.filter(primary_key != item_id)
    return query.first() is not None


def _eliminar_registro(registro, nombre, endpoint):
    db.session.delete(registro)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash(
            f"No se pudo eliminar {nombre} porque existen datos relacionados.",
            "error"
        )
    else:
        flash(f"{nombre.capitalize()} eliminado correctamente.")
    return redirect(url_for(endpoint))


@maintenance_bp.route("/")
@login_required
@admin_required
def index():
    return render_template("mantenimientos/index.html")


@maintenance_bp.route("/usuarios")
@login_required
@admin_required
def usuarios():
    users = User.query.order_by(User.Usuario).all()
    return render_template("mantenimientos/usuarios.html", usuarios=users)


@maintenance_bp.route("/usuarios/<int:user_id>/resetear-2fa", methods=["POST"])
@login_required
@admin_required
def resetear_2fa(user_id):
    user = db.session.get(User, user_id)
    if user is None:
        abort(404)
    user.totp_secret = None
    user.totp_verificado = False
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        flash("No se pudo resetear la verificaci├│n 2FA.", "error")
    else:
        flash("Verificaci├│n 2FA reseteada correctamente.")
    return redirect(url_for("maintenance.usuarios"))


@maintenance_bp.route("/empresas/<int:empresa_id>/grupos")
@login_required
@admin_required
def grupos_por_empresa(empresa_id):
    empresa = db.session.get(Empresa, empresa_id)
    if empresa is None:
        abort(404)
    return jsonify([
        {"id": grupo.IdGrupo, "nombre": grupo.NombreGrupo}
        for grupo in empresa.grupos
    ])


@maintenance_bp.route("/usuarios/nuevo", methods=["GET", "POST"])
@maintenance_bp.route("/usuarios/<int:user_id>/editar", methods=["GET", "POST"])
@login_required
@admin_required
def editar_usuario(user_id=None):
    user = db.session.get(User, user_id) if user_id is not None else User()
    if user is None:
        abort(404)

    perfiles = Perfil.query.order_by(Perfil.NombrePerfil).all()
    empresas = Empresa.query.order_by(Empresa.NombreEmpresa).all()
    valores = {
        "usuario": user.Usuario or "",
        "nombre": user.NombreCompleto or "",
        "correo": user.Correo or "",
        "perfil_id": str(user.IdPerfil or ""),
        "empresa_id": str(user.IdEmpresa or ""),
        "grupo_id": str(user.IdGrupo or ""),
        "activo": user.Activo is not False,
        "mostrar_en_listas": user.MostrarEnListas is not False
    }
    errores = []

    if request.method == "POST":
        valores.update({
            "usuario": request.form.get("usuario", "").strip(),
            "nombre": request.form.get("nombre", "").strip(),
            "correo": request.form.get("correo", "").strip(),
            "perfil_id": request.form.get("perfil_id", ""),
            "empresa_id": request.form.get("empresa_id", ""),
            "grupo_id": request.form.get("grupo_id", ""),
            "activo": request.form.get("activo") == "on",
            "mostrar_en_listas": (
                request.form.get("mostrar_en_listas") == "on"
            )
        })
        password = request.form.get("password", "")

        if not valores["usuario"]:
            errores.append("El usuario es obligatorio.")
        elif len(valores["usuario"]) > 100:
            errores.append("El usuario no puede superar los 100 caracteres.")
        elif _is_duplicate(User, User.Usuario, valores["usuario"], user_id):
            errores.append("El nombre de usuario ya est├í registrado.")

        if not valores["nombre"]:
            errores.append("El nombre completo es obligatorio.")
        elif len(valores["nombre"]) > 200:
            errores.append("El nombre completo no puede superar los 200 caracteres.")

        if not valores["correo"]:
            errores.append("El correo es obligatorio.")
        elif len(valores["correo"]) > 200 or "@" not in valores["correo"]:
            errores.append("Ingresa un correo v├ílido de hasta 200 caracteres.")

        perfil = db.session.get(Perfil, valores["perfil_id"])
        empresa = db.session.get(Empresa, valores["empresa_id"])
        grupo = db.session.get(GrupoTrabajo, valores["grupo_id"])
        if perfil is None:
            errores.append("Selecciona un perfil v├ílido.")
        if empresa is None:
            errores.append("Selecciona una empresa v├ílida.")
        if grupo is None:
            errores.append("Selecciona un grupo v├ílido.")
        elif empresa is not None and grupo not in empresa.grupos:
            errores.append("El grupo seleccionado no pertenece a la empresa.")

        if user_id is None and len(password) < 8:
            errores.append("La contrase├▒a debe tener al menos 8 caracteres.")
        elif password and len(password) < 8:
            errores.append("La contrase├▒a debe tener al menos 8 caracteres.")

        if errores:
            return render_template(
                "mantenimientos/usuario_form.html",
                usuario=user,
                valores=valores,
                perfiles=perfiles,
                empresas=empresas,
                errores=errores
            ), 400

        # Evitar que un administrador elimine la ├║ltima cuenta de administrador.
        if (
            user_id is not None
            and user.EsAdministrador
            and (not perfil.EsAdministrador or not valores["activo"])
        ):
            administradores = User.query.join(Perfil).filter(
                Perfil.EsAdministrador.is_(True)
            ).count()
            if administradores <= 1:
                errores.append(
                    "No se puede quitar ni desactivar el ├║ltimo usuario administrador."
                )
                return render_template(
                    "mantenimientos/usuario_form.html",
                    usuario=user,
                    valores=valores,
                    perfiles=perfiles,
                    empresas=empresas,
                    errores=errores
                ), 400

        user.Usuario = valores["usuario"]
        user.NombreCompleto = valores["nombre"]
        user.Correo = valores["correo"]
        user.IdPerfil = perfil.IdPerfil
        user.IdEmpresa = empresa.IdEmpresa
        user.IdGrupo = grupo.IdGrupo
        user.Activo = valores["activo"]
        user.MostrarEnListas = valores["mostrar_en_listas"]
        if password:
            user.PasswordHash = bcrypt.hashpw(
                password.encode("utf-8"),
                bcrypt.gensalt()
            ).decode("utf-8")

        db.session.add(user)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("No fue posible guardar el usuario por un dato duplicado.", "error")
            return redirect(url_for("maintenance.usuarios"))

        flash("Usuario guardado correctamente.")
        return redirect(url_for("maintenance.usuarios"))

    return render_template(
        "mantenimientos/usuario_form.html",
        usuario=user,
        valores=valores,
        perfiles=perfiles,
        empresas=empresas,
        errores=errores
    )


@maintenance_bp.route("/perfiles")
@login_required
@admin_required
def perfiles():
    return render_template(
        "mantenimientos/perfiles.html",
        perfiles=Perfil.query.order_by(Perfil.NombrePerfil).all()
    )


@maintenance_bp.route("/perfiles/nuevo", methods=["GET", "POST"])
@maintenance_bp.route("/perfiles/<int:perfil_id>/editar", methods=["GET", "POST"])
@login_required
@admin_required
def editar_perfil(perfil_id=None):
    perfil = db.session.get(Perfil, perfil_id) if perfil_id is not None else Perfil()
    if perfil is None:
        abort(404)

    errores = []
    nombre = perfil.NombrePerfil or ""
    es_administrador = bool(perfil.EsAdministrador)
    if request.method == "POST":
        nombre = request.form.get("nombre", "").strip()
        es_administrador = request.form.get("es_administrador") == "on"
        if not nombre:
            errores.append("El nombre del perfil es obligatorio.")
        elif len(nombre) > 100:
            errores.append("El nombre del perfil no puede superar los 100 caracteres.")
        elif _is_duplicate(Perfil, Perfil.NombrePerfil, nombre, perfil_id):
            errores.append("Ya existe un perfil con ese nombre.")

        if perfil.IdPerfil and perfil.EsAdministrador and not es_administrador:
            administradores = User.query.join(Perfil).filter(
                Perfil.EsAdministrador.is_(True)
            ).count()
            asignados = User.query.filter_by(IdPerfil=perfil.IdPerfil).count()
            if administradores <= asignados:
                errores.append("No se puede quitar el ├║ltimo perfil administrador.")

        if errores:
            return render_template(
                "mantenimientos/perfil_form.html",
                perfil=perfil,
                nombre=nombre,
                es_administrador=es_administrador,
                errores=errores
            ), 400

        perfil.NombrePerfil = nombre
        perfil.EsAdministrador = es_administrador
        db.session.add(perfil)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("No fue posible guardar el perfil por un nombre duplicado.", "error")
            return redirect(url_for("maintenance.perfiles"))

        flash("Perfil guardado correctamente.")
        return redirect(url_for("maintenance.perfiles"))

    return render_template(
        "mantenimientos/perfil_form.html",
        perfil=perfil,
        nombre=nombre,
        es_administrador=es_administrador,
        errores=errores
    )


@maintenance_bp.route("/tipos-ticket")
@login_required
@admin_required
def tipos_ticket():
    return render_template(
        "mantenimientos/tipos_ticket.html",
        tipos_ticket=TipoTicket.query.order_by(TipoTicket.NombreTipo).all()
    )


@maintenance_bp.route("/tipos-ticket/nuevo", methods=["GET", "POST"])
@maintenance_bp.route(
    "/tipos-ticket/<int:tipo_id>/editar",
    methods=["GET", "POST"]
)
@login_required
@admin_required
def editar_tipo_ticket(tipo_id=None):
    tipo = (
        db.session.get(TipoTicket, tipo_id)
        if tipo_id is not None
        else TipoTicket()
    )
    if tipo is None:
        abort(404)

    errores = []
    nombre = tipo.NombreTipo or ""
    if request.method == "POST":
        nombre = request.form.get("nombre", "").strip()
        if not nombre:
            errores.append("El nombre del tipo es obligatorio.")
        elif len(nombre) > 100:
            errores.append("El nombre del tipo no puede superar los 100 caracteres.")
        elif any(
            otro_tipo.IdTipoTicket != tipo.IdTipoTicket
            and otro_tipo.NombreTipo.casefold() == nombre.casefold()
            for otro_tipo in TipoTicket.query.all()
        ):
            errores.append("Ya existe un tipo con ese nombre.")

        if errores:
            return render_template(
                "mantenimientos/tipo_ticket_form.html",
                tipo=tipo,
                nombre=nombre,
                errores=errores
            ), 400

        tipo.NombreTipo = nombre
        db.session.add(tipo)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("No fue posible guardar el tipo por un nombre duplicado.", "error")
            return redirect(url_for("maintenance.tipos_ticket"))

        flash("Tipo guardado correctamente.")
        return redirect(url_for("maintenance.tipos_ticket"))

    return render_template(
        "mantenimientos/tipo_ticket_form.html",
        tipo=tipo,
        nombre=nombre,
        errores=errores
    )


@maintenance_bp.route("/sla")
@login_required
@admin_required
def slas():
    configuraciones = SlaConfig.query.join(Empresa).join(GrupoTrabajo).join(TipoTicket).order_by(
        Empresa.NombreEmpresa, GrupoTrabajo.NombreGrupo, TipoTicket.NombreTipo, SlaConfig.TipoSla
    ).all()
    return render_template(
        "mantenimientos/slas.html",
        configuraciones=configuraciones,
        etiquetas_sla=dict(TIPOS_SLA),
        resumenes_horario={
            configuracion.IdSlaConfig: _resumen_horario_sla(configuracion)
            for configuracion in configuraciones
        }
    )


@maintenance_bp.route("/sla/nuevo", methods=["GET", "POST"])
@maintenance_bp.route("/sla/<int:sla_id>/editar", methods=["GET", "POST"])
@login_required
@admin_required
def editar_sla(sla_id=None):
    configuracion = (
        db.session.get(SlaConfig, sla_id)
        if sla_id is not None else SlaConfig(Activo=True)
    )
    if configuracion is None:
        abort(404)

    empresas = Empresa.query.order_by(Empresa.NombreEmpresa).all()
    empresa_id = str(configuracion.IdEmpresa or "")
    grupo_id = str(configuracion.IdGrupo or "")
    tipo_ticket_id = str(configuracion.IdTipoTicket or "")
    tipo_sla = configuracion.TipoSla or ""
    activo = configuracion.Activo is not False
    horas = (
        str(Decimal(configuracion.TiempoRespuestaMinutos) / Decimal(60))
        if configuracion.TiempoRespuestaMinutos else ""
    )
    porcentaje_verde = str(
        configuracion.PorcentajeVerde
        if configuracion.PorcentajeVerde is not None else 70
    )
    porcentaje_amarillo = str(
        configuracion.PorcentajeAmarillo
        if configuracion.PorcentajeAmarillo is not None else 30
    )
    es_24x7 = bool(configuracion.Es24x7)
    lunes_jueves_activo = bool(configuracion.LunesJuevesActivo)
    lunes_jueves_hora_inicio = (
        configuracion.LunesJuevesHoraInicio or "09:00"
    )
    lunes_jueves_hora_fin = configuracion.LunesJuevesHoraFin or "18:00"
    viernes_activo = bool(configuracion.ViernesActivo)
    viernes_hora_inicio = configuracion.ViernesHoraInicio or "09:00"
    viernes_hora_fin = configuracion.ViernesHoraFin or "18:00"
    errores = []

    if request.method == "POST":
        empresa_id = request.form.get("empresa_id", "").strip()
        grupo_id = request.form.get("grupo_id", "").strip()
        tipo_ticket_id = request.form.get("tipo_ticket_id", "").strip()
        tipo_sla = request.form.get("tipo_sla", "").strip().upper()
        horas = request.form.get("horas", "").strip().replace(",", ".")
        activo = request.form.get("activo") == "on"
        porcentaje_verde = request.form.get("porcentaje_verde", "").strip()
        porcentaje_amarillo = request.form.get(
            "porcentaje_amarillo", ""
        ).strip()
        es_24x7 = request.form.get("es_24x7") == "on"
        lunes_jueves_seleccionado = (
            request.form.get("lunes_jueves_activo") == "on"
        )
        viernes_seleccionado = request.form.get("viernes_activo") == "on"
        lunes_jueves_activo = (
            lunes_jueves_seleccionado and not es_24x7
        )
        viernes_activo = viernes_seleccionado and not es_24x7

        lunes_jueves_hora_inicio = request.form.get(
            "lunes_jueves_hora_inicio", ""
        ).strip()
        lunes_jueves_hora_fin = request.form.get(
            "lunes_jueves_hora_fin", ""
        ).strip()
        viernes_hora_inicio = request.form.get(
            "viernes_hora_inicio", ""
        ).strip()
        viernes_hora_fin = request.form.get(
            "viernes_hora_fin", ""
        ).strip()

        errores.extend(_validar_horario_sla(
            es_24x7,
            lunes_jueves_seleccionado,
            lunes_jueves_hora_inicio,
            lunes_jueves_hora_fin,
            viernes_seleccionado,
            viernes_hora_inicio,
            viernes_hora_fin
        ))

        if not lunes_jueves_activo:
            lunes_jueves_hora_inicio = (
                lunes_jueves_hora_inicio
                or configuracion.LunesJuevesHoraInicio
                or "09:00"
            )
            lunes_jueves_hora_fin = (
                lunes_jueves_hora_fin
                or configuracion.LunesJuevesHoraFin
                or "18:00"
            )

        if not viernes_activo:
            viernes_hora_inicio = (
                viernes_hora_inicio
                or configuracion.ViernesHoraInicio
                or "09:00"
            )
            viernes_hora_fin = (
                viernes_hora_fin
                or configuracion.ViernesHoraFin
                or "18:00"
            )

        empresa = db.session.get(Empresa, int(empresa_id)) if empresa_id.isdigit() else None
        grupo = db.session.get(GrupoTrabajo, int(grupo_id)) if grupo_id.isdigit() else None
        tipo_ticket = db.session.get(TipoTicket, int(tipo_ticket_id)) if tipo_ticket_id.isdigit() else None
        if empresa is None:
            errores.append("Selecciona una empresa v├ílida.")
        if grupo is None or empresa is None or grupo not in empresa.grupos:
            errores.append("Selecciona un grupo asociado a la empresa.")
        if tipo_ticket is None:
            errores.append("Selecciona un tipo de ticket v├ílido.")
        if tipo_sla not in TIPOS_SLA_VALIDOS:
            errores.append("Selecciona un tipo de SLA v├ílido.")

        minutos = None
        try:
            horas_decimal = Decimal(horas)
            minutos_decimal = horas_decimal * 60
            if not horas_decimal.is_finite() or horas_decimal <= 0:
                errores.append("El tiempo de respuesta debe ser mayor a 0 horas.")
            elif minutos_decimal != minutos_decimal.to_integral_value():
                errores.append("El tiempo debe equivaler a un n├║mero entero de minutos.")
            else:
                minutos = int(minutos_decimal)
        except (InvalidOperation, ValueError):
            errores.append("Ingresa un tiempo de respuesta v├ílido en horas.")

        try:
            porcentaje_verde_entero = int(porcentaje_verde)
            porcentaje_amarillo_entero = int(porcentaje_amarillo)
            if not (
                1 <= porcentaje_amarillo_entero
                < porcentaje_verde_entero <= 100
            ):
                raise ValueError
        except ValueError:
            mensaje_umbral = (
                "El umbral amarillo debe ser menor que el umbral verde "
                "y ambos deben estar entre 1% y 100%."
            )
            errores.append(mensaje_umbral)
            flash(mensaje_umbral, "error")

        if (
            empresa is not None
            and grupo is not None
            and grupo in empresa.grupos
            and tipo_ticket is not None
            and tipo_sla in TIPOS_SLA_VALIDOS
            and not errores
        ):
            duplicado = SlaConfig.query.filter_by(
                IdEmpresa=empresa.IdEmpresa,
                IdGrupo=grupo.IdGrupo,
                IdTipoTicket=tipo_ticket.IdTipoTicket
            )
            if configuracion.IdSlaConfig:
                duplicado = duplicado.filter(
                    SlaConfig.IdSlaConfig != configuracion.IdSlaConfig
                )
            existente = duplicado.first()
            if existente:
                flash(
                    "Ya existe una configuraci├│n SLA para esa empresa, grupo y tipo de ticket.",
                    "error"
                )
                return redirect(url_for(
                    "maintenance.editar_sla", sla_id=existente.IdSlaConfig
                ))

        if errores:
            grupos = empresa.grupos if empresa else []
            return render_template(
                "mantenimientos/sla_form.html",
                configuracion=configuracion, empresas=empresas, grupos=grupos,
                tipos_ticket=TipoTicket.query.order_by(TipoTicket.NombreTipo).all(),
                empresa_id=empresa_id, grupo_id=grupo_id, tipo_ticket_id=tipo_ticket_id, tipo_sla=tipo_sla,
                horas=horas, activo=activo, tipos_sla=TIPOS_SLA,
                porcentaje_verde=porcentaje_verde,
                porcentaje_amarillo=porcentaje_amarillo,
                es_24x7=es_24x7,
                lunes_jueves_activo=lunes_jueves_activo,
                lunes_jueves_hora_inicio=lunes_jueves_hora_inicio,
                lunes_jueves_hora_fin=lunes_jueves_hora_fin,
                viernes_activo=viernes_activo,
                viernes_hora_inicio=viernes_hora_inicio,
                viernes_hora_fin=viernes_hora_fin,
                errores=errores
            ), 400

        configuracion.IdEmpresa = empresa.IdEmpresa
        configuracion.IdGrupo = grupo.IdGrupo
        configuracion.IdTipoTicket = tipo_ticket.IdTipoTicket
        configuracion.TipoSla = tipo_sla
        configuracion.TiempoRespuestaMinutos = minutos
        configuracion.PorcentajeVerde = porcentaje_verde_entero
        configuracion.PorcentajeAmarillo = porcentaje_amarillo_entero
        configuracion.Es24x7 = es_24x7
        configuracion.LunesJuevesActivo = lunes_jueves_activo
        configuracion.LunesJuevesHoraInicio = lunes_jueves_hora_inicio
        configuracion.LunesJuevesHoraFin = lunes_jueves_hora_fin
        configuracion.ViernesActivo = viernes_activo
        configuracion.ViernesHoraInicio = viernes_hora_inicio
        configuracion.ViernesHoraFin = viernes_hora_fin
        configuracion.Activo = activo
        db.session.add(configuracion)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash(
                "Ya existe esa combinaci├│n de empresa, grupo y tipo de ticket para SLA.",
                "error"
            )
            return redirect(url_for("maintenance.slas"))
        flash("Configuraci├│n de SLA guardada correctamente.")
        return redirect(url_for("maintenance.slas"))

    empresa = db.session.get(Empresa, int(empresa_id)) if empresa_id.isdigit() else None
    return render_template(
        "mantenimientos/sla_form.html",
        configuracion=configuracion, empresas=empresas,
        tipos_ticket=TipoTicket.query.order_by(TipoTicket.NombreTipo).all(),
        grupos=empresa.grupos if empresa else [],
        empresa_id=empresa_id, grupo_id=grupo_id, tipo_ticket_id=tipo_ticket_id, tipo_sla=tipo_sla,
        horas=horas, activo=activo, tipos_sla=TIPOS_SLA,
        porcentaje_verde=porcentaje_verde,
        porcentaje_amarillo=porcentaje_amarillo,
        es_24x7=es_24x7,
        lunes_jueves_activo=lunes_jueves_activo,
        lunes_jueves_hora_inicio=lunes_jueves_hora_inicio,
        lunes_jueves_hora_fin=lunes_jueves_hora_fin,
        viernes_activo=viernes_activo,
        viernes_hora_inicio=viernes_hora_inicio,
        viernes_hora_fin=viernes_hora_fin,
        errores=errores
    )


@maintenance_bp.route("/sla/<int:sla_id>/eliminar", methods=["POST"])
@login_required
@admin_required
def eliminar_sla(sla_id):
    configuracion = db.session.get(SlaConfig, sla_id)
    if configuracion is None:
        abort(404)
    if Ticket.query.filter_by(IdSlaConfig=sla_id).first():
        flash(
            "No se puede eliminar el SLA porque est├í asociado a tickets. Puedes desactivarlo.",
            "error"
        )
        return redirect(url_for("maintenance.slas"))
    return _eliminar_registro(configuracion, "la configuraci├│n SLA", "maintenance.slas")


@maintenance_bp.route("/empresas")
@login_required
@admin_required
def empresas():
    return render_template(
        "mantenimientos/empresas.html",
        empresas=Empresa.query.order_by(Empresa.NombreEmpresa).all()
    )


@maintenance_bp.route("/empresas/nueva", methods=["GET", "POST"])
@maintenance_bp.route("/empresas/<int:empresa_id>/editar", methods=["GET", "POST"])
@login_required
@admin_required
def editar_empresa(empresa_id=None):
    empresa = db.session.get(Empresa, empresa_id) if empresa_id is not None else Empresa()
    if empresa is None:
        abort(404)

    errores = []
    nombre = empresa.NombreEmpresa or ""
    nombre_servicio = empresa.NombreServicio or ""
    fecha_inicio = (
        empresa.FechaInicio.isoformat() if empresa.FechaInicio else ""
    )
    if request.method == "POST":
        nombre = request.form.get("nombre", "").strip()
        nombre_servicio = request.form.get("nombre_servicio", "").strip()
        fecha_inicio = request.form.get("fecha_inicio", "").strip()
        fecha_inicio_valor = None
        archivo_logo = request.files.get("logo")
        logo = None
        logo_mime_type = None

        if not nombre:
            errores.append("El nombre de la empresa es obligatorio.")
        elif len(nombre) > 200:
            errores.append("El nombre de la empresa no puede superar los 200 caracteres.")
        elif _is_duplicate(Empresa, Empresa.NombreEmpresa, nombre, empresa_id):
            errores.append("Ya existe una empresa con ese nombre.")

        if not nombre_servicio:
            errores.append("El nombre del servicio es obligatorio.")
        elif len(nombre_servicio) > 200:
            errores.append("El nombre del servicio no puede superar los 200 caracteres.")

        if fecha_inicio:
            try:
                fecha_inicio_valor = datetime.strptime(
                    fecha_inicio,
                    "%Y-%m-%d"
                ).date()
            except ValueError:
                errores.append("La fecha de inicio no es v├ílida.")
            else:
                if fecha_inicio_valor.isoformat() != fecha_inicio:
                    errores.append("La fecha de inicio no es v├ílida.")

        if archivo_logo and archivo_logo.filename:
            try:
                logo, logo_mime_type = _leer_logo(archivo_logo)
            except ValueError as error:
                errores.append(str(error))

        if errores:
            return render_template(
                "mantenimientos/empresa_form.html",
                empresa=empresa,
                nombre=nombre,
                nombre_servicio=nombre_servicio,
                fecha_inicio=fecha_inicio,
                errores=errores
            ), 400

        empresa.NombreEmpresa = nombre
        empresa.NombreServicio = nombre_servicio
        empresa.FechaInicio = fecha_inicio_valor
        if logo is not None:
            empresa.LogoEmpresa = logo
            empresa.LogoMimeType = logo_mime_type
        db.session.add(empresa)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("No fue posible guardar la empresa por un nombre duplicado.", "error")
            return redirect(url_for("maintenance.empresas"))

        flash("Empresa guardada correctamente.")
        return redirect(url_for("maintenance.empresas"))

    return render_template(
        "mantenimientos/empresa_form.html",
        empresa=empresa,
        nombre=nombre,
        nombre_servicio=nombre_servicio,
        fecha_inicio=fecha_inicio,
        errores=errores
    )


@maintenance_bp.route("/grupos")
@login_required
@admin_required
def grupos():
    return render_template(
        "mantenimientos/grupos.html",
        grupos=GrupoTrabajo.query.order_by(GrupoTrabajo.NombreGrupo).all()
    )


@maintenance_bp.route("/grupos/nuevo", methods=["GET", "POST"])
@maintenance_bp.route("/grupos/<int:grupo_id>/editar", methods=["GET", "POST"])
@login_required
@admin_required
def editar_grupo(grupo_id=None):
    grupo = (
        db.session.get(GrupoTrabajo, grupo_id)
        if grupo_id is not None
        else GrupoTrabajo()
    )
    if grupo is None:
        abort(404)

    empresas = Empresa.query.order_by(Empresa.NombreEmpresa).all()
    nombre = grupo.NombreGrupo or ""
    empresa_ids = [str(empresa.IdEmpresa) for empresa in grupo.empresas]
    errores = []

    if request.method == "POST":
        nombre = request.form.get("nombre", "").strip()
        empresa_ids = list(dict.fromkeys(request.form.getlist("empresa_ids")))
        empresas_seleccionadas = [
            empresa for empresa in empresas
            if str(empresa.IdEmpresa) in empresa_ids
        ]

        if not nombre:
            errores.append("El nombre del grupo es obligatorio.")
        elif len(nombre) > 150:
            errores.append("El nombre del grupo no puede superar los 150 caracteres.")
        elif any(
            otro_grupo.IdGrupo != grupo.IdGrupo
            and otro_grupo.NombreGrupo.casefold() == nombre.casefold()
            for otro_grupo in GrupoTrabajo.query.all()
        ):
            errores.append("Ya existe un grupo con ese nombre.")

        if not empresas_seleccionadas:
            errores.append("Asigna el grupo al menos a una empresa.")
        if len(empresas_seleccionadas) != len(empresa_ids):
            errores.append("Selecciona empresas v├ílidas.")
        if grupo.IdGrupo:
            empresas_seleccionadas_ids = {
                empresa.IdEmpresa for empresa in empresas_seleccionadas
            }
            for empresa_actual in grupo.empresas:
                if (
                    empresa_actual.IdEmpresa not in empresas_seleccionadas_ids
                    and User.query.filter_by(
                        IdEmpresa=empresa_actual.IdEmpresa,
                        IdGrupo=grupo.IdGrupo
                    ).first()
                ):
                    errores.append(
                        "No puedes quitar una empresa con usuarios asignados a este grupo."
                    )
                    break

        if errores:
            return render_template(
                "mantenimientos/grupo_form.html",
                grupo=grupo,
                nombre=nombre,
                empresas=empresas,
                empresa_ids=empresa_ids,
                errores=errores
            ), 400

        grupo.NombreGrupo = nombre
        grupo.empresas = empresas_seleccionadas
        db.session.add(grupo)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("No fue posible guardar el grupo por un nombre duplicado.", "error")
            return redirect(url_for("maintenance.grupos"))

        flash("Grupo guardado correctamente.")
        return redirect(url_for("maintenance.grupos"))

    return render_template(
        "mantenimientos/grupo_form.html",
        grupo=grupo,
        nombre=nombre,
        empresas=empresas,
        empresa_ids=empresa_ids,
        errores=errores
    )


@maintenance_bp.route("/usuarios/<int:user_id>/eliminar", methods=["POST"])
@login_required
@admin_required
def eliminar_usuario(user_id):
    usuario = db.session.get(User, user_id)
    if usuario is None:
        abort(404)
    if usuario.IdUsuario == current_user.IdUsuario:
        flash("No puedes eliminar la cuenta con la que iniciaste sesi├│n.", "error")
        return redirect(url_for("maintenance.usuarios"))
    if Ticket.query.filter_by(UsuarioCreacion=usuario.IdUsuario).first():
        flash(
            "No se puede eliminar el usuario porque tiene tickets asociados.",
            "error"
        )
        return redirect(url_for("maintenance.usuarios"))
    if usuario.EsAdministrador and not User.query.join(Perfil).filter(
        Perfil.EsAdministrador.is_(True),
        User.IdUsuario != usuario.IdUsuario
    ).first():
        flash(
            "No se puede eliminar el ├║ltimo usuario administrador.",
            "error"
        )
        return redirect(url_for("maintenance.usuarios"))
    return _eliminar_registro(
        usuario,
        "el usuario",
        "maintenance.usuarios"
    )


@maintenance_bp.route("/perfiles/<int:perfil_id>/eliminar", methods=["POST"])
@login_required
@admin_required
def eliminar_perfil(perfil_id):
    perfil = db.session.get(Perfil, perfil_id)
    if perfil is None:
        abort(404)
    if User.query.filter_by(IdPerfil=perfil.IdPerfil).first():
        flash(
            "No se puede eliminar el perfil porque est├í asignado a usuarios.",
            "error"
        )
        return redirect(url_for("maintenance.perfiles"))
    if perfil.EsAdministrador and not Perfil.query.filter(
        Perfil.EsAdministrador.is_(True),
        Perfil.IdPerfil != perfil.IdPerfil
    ).first():
        flash(
            "No se puede eliminar el ├║ltimo perfil administrador.",
            "error"
        )
        return redirect(url_for("maintenance.perfiles"))
    return _eliminar_registro(
        perfil,
        "el perfil",
        "maintenance.perfiles"
    )


@maintenance_bp.route(
    "/tipos-ticket/<int:tipo_id>/eliminar",
    methods=["POST"]
)
@login_required
@admin_required
def eliminar_tipo_ticket(tipo_id):
    tipo = db.session.get(TipoTicket, tipo_id)
    if tipo is None:
        abort(404)
    if Ticket.query.filter_by(IdTipoTicket=tipo.IdTipoTicket).first():
        flash(
            "No se puede eliminar el tipo porque est├í asociado a tickets.",
            "error"
        )
        return redirect(url_for("maintenance.tipos_ticket"))
    return _eliminar_registro(
        tipo,
        "el tipo de ticket",
        "maintenance.tipos_ticket"
    )


@maintenance_bp.route("/empresas/<int:empresa_id>/eliminar", methods=["POST"])
@login_required
@admin_required
def eliminar_empresa(empresa_id):
    empresa = db.session.get(Empresa, empresa_id)
    if empresa is None:
        abort(404)
    if User.query.filter_by(IdEmpresa=empresa.IdEmpresa).first():
        flash(
            "No se puede eliminar la empresa porque tiene usuarios asignados.",
            "error"
        )
        return redirect(url_for("maintenance.empresas"))
    return _eliminar_registro(
        empresa,
        "la empresa",
        "maintenance.empresas"
    )


@maintenance_bp.route("/grupos/<int:grupo_id>/eliminar", methods=["POST"])
@login_required
@admin_required
def eliminar_grupo(grupo_id):
    grupo = db.session.get(GrupoTrabajo, grupo_id)
    if grupo is None:
        abort(404)
    if User.query.filter_by(IdGrupo=grupo.IdGrupo).first():
        flash(
            "No se puede eliminar el grupo porque tiene usuarios asignados.",
            "error"
        )
        return redirect(url_for("maintenance.grupos"))
    return _eliminar_registro(
        grupo,
        "el grupo",
        "maintenance.grupos"
    )



@maintenance_bp.route('/empresas/<int:empresa_id>/logo')
@login_required
def logo_empresa(empresa_id):

    empresa = Empresa.query.get_or_404(empresa_id)

    if not empresa.LogoEmpresa:
        abort(404)

    mime_type = empresa.LogoMimeType or 'image/png'

    return send_file(
        BytesIO(empresa.LogoEmpresa),
        mimetype=mime_type,
        download_name=f'logo_empresa_{empresa_id}',
        as_attachment=False
    )