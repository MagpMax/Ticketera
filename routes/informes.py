from datetime import datetime
from functools import wraps

from flask import Blueprint, abort, jsonify, render_template, request
from flask_login import current_user, login_required
from sqlalchemy import extract, func

from models import db
from models.company import Empresa
from models.ticket import Ticket
from models.tipo_ticket import TipoTicket
from models.user import User

informes_bp = Blueprint("informes", __name__)


def admin_required(view):
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if not (current_user.EsAdministrador or current_user.EsCliente):
            abort(403)
        return view(*args, **kwargs)

    return wrapped_view

@informes_bp.get("/informes")

@login_required
@admin_required
def pagina_informes():
    empresas = (
        Empresa.query.order_by(Empresa.NombreEmpresa).all()
        if current_user.EsAdministrador
        else Empresa.query.filter_by(IdEmpresa=current_user.IdEmpresa).all()
        if current_user.EsCliente and current_user.IdEmpresa is not None
        else []
    )
    empresa_ids = {str(empresa.IdEmpresa) for empresa in empresas}

    empresa_id = (
        str(current_user.IdEmpresa)
        if current_user.EsCliente and current_user.IdEmpresa is not None
        else request.args.get("empresa_id", "")
    )
    if empresa_id not in empresa_ids:
        empresa_id = ""

    grupos_por_empresa = {
        str(empresa.IdEmpresa): [
            {"id": grupo.IdGrupo, "nombre": grupo.NombreGrupo}
            for grupo in empresa.grupos
        ]
        for empresa in empresas
    }
    grupo_ids_validos = {
        str(grupo["id"])
        for grupo in grupos_por_empresa.get(empresa_id, [])
    }
    grupos_seleccionados = [
        grupo_id
        for grupo_id in request.args.getlist("grupo_ids")
        if grupo_id in grupo_ids_validos
    ]

    return render_template(
        "informes.html",
        empresas=empresas,
        empresa_id=empresa_id,
        grupos_por_empresa=grupos_por_empresa,
        grupos_seleccionados=grupos_seleccionados,
        anios=2026,
    )