"""
Rutas Flask del módulo de informes.

Las funciones auxiliares se encuentran en funciones.py.
Se conserva el nombre del Blueprint y los endpoints existentes.
"""

import json
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from functools import wraps

from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    render_template,
    request,
    send_file,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import and_, or_

from docx import Document

from models.company import Empresa
from models.ticket import Ticket
from models.user import User

from .funciones import (
    directorio_informes,
    eliminar_informes_anteriores,
    obtener_archivo_metadata,
    reemplazar_variables_documento,
    reemplazar_logo_documento,
    completar_tabla_actividades,
    completar_tablas_por_profesional,
    formatear_fecha,
    convertir_word_a_pdf,
    obtener_hito,
)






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
        else Empresa.query.filter_by(
            IdEmpresa=current_user.IdEmpresa
        ).all()
        if current_user.EsCliente and current_user.IdEmpresa is not None
        else []
    )

    empresa_ids = {
        str(empresa.IdEmpresa)
        for empresa in empresas
    }

    empresa_id = (
        str(current_user.IdEmpresa)
        if current_user.EsCliente
        and current_user.IdEmpresa is not None
        else request.args.get("empresa_id", "")
    )

    if empresa_id not in empresa_ids:
        empresa_id = ""

    grupos_por_empresa = {
        str(empresa.IdEmpresa): [
            {
                "id": grupo.IdGrupo,
                "nombre": grupo.NombreGrupo,
            }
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

    anio_actual = datetime.now().year

    return render_template(
        "informes.html",
        empresas=empresas,
        empresa_id=empresa_id,
        grupos_por_empresa=grupos_por_empresa,
        grupos_seleccionados=grupos_seleccionados,
        anios=anio_actual,
    )


@informes_bp.post("/informes/generar")
@login_required
@admin_required
def generar_informe():

    try:
        empresa_id = request.form.get("empresa_id", "").strip()
        grupos_ids = request.form.getlist("grupo_ids")
        anio = int(request.form.get("anio"))
        mes = int(request.form.get("mes"))
        tipo_informe = request.form.get("tipo_informe", "mensual").strip().lower()
        semana = request.form.get("semana", "").strip()
        comentarios = request.form.get("comentarios", "")




        if not empresa_id:
            return jsonify({
                "error": "Debes seleccionar un cliente."
            }), 400

        if mes < 1 or mes > 12:
            return jsonify({
                "error": "El mes seleccionado no es válido."
            }), 400

        # -------------------------------------------------
        # VALIDAR EMPRESA
        # -------------------------------------------------

        empresa = Empresa.query.filter_by(
            IdEmpresa=int(empresa_id)
        ).first()

        if not empresa:
            return jsonify({
                "error": "El cliente seleccionado no existe."
            }), 404

        if current_user.EsCliente:
            if empresa.IdEmpresa != current_user.IdEmpresa:
                abort(403)

        # -------------------------------------------------
        # VALIDAR GRUPOS
        # -------------------------------------------------

        grupos_validos = {
            str(grupo.IdGrupo)
            for grupo in empresa.grupos
        }

        if any(grupo_id not in grupos_validos for grupo_id in grupos_ids):
            abort(403)

        grupos_ids_int = [int(grupo_id) for grupo_id in grupos_ids]

        # -------------------------------------------------
        # DEFINIR PERÍODO
        # -------------------------------------------------

        if tipo_informe == "semanal":
            if not semana:
                return jsonify({
                    "error": "Debes seleccionar una semana para el informe semanal."
                }), 400

            try:
                numero_semana = int(semana)
            except (TypeError, ValueError):
                return jsonify({
                    "error": "La semana seleccionada no es válida."
                }), 400


                    
            # Se utiliza la misma distribución de semanas que en el formulario:
            # 1-7, 8-14, 15-21, 22-28 y 29 hasta el último día del mes.
            ultimo_dia = (
                datetime(anio + (mes // 12), (mes % 12) + 1, 1)
                - timedelta(days=1)
            ).day
            total_semanas = (ultimo_dia + 6) // 7

            if numero_semana < 1 or numero_semana > total_semanas:
                return jsonify({
                    "error": "La semana seleccionada no corresponde al mes indicado."
                }), 400

            dia_inicio = (numero_semana - 1) * 7 + 1
            dia_fin = min(numero_semana * 7, ultimo_dia)

            # Evita que se solicite una semana futura del mes en curso,
            # aunque alguien manipule manualmente el formulario.
            hoy = datetime.now().date()
            if anio == hoy.year and mes == hoy.month and dia_inicio > hoy.day:
                return jsonify({
                    "error": "La semana seleccionada todavía no comienza."
                }), 400

            fecha_inicio = datetime(anio, mes, dia_inicio)
            # Límite exclusivo: incluye todos los registros del último día.
            fecha_termino = datetime(anio, mes, dia_fin) + timedelta(days=1)

        else:
            semana = ""
            fecha_inicio = datetime(anio, mes, 1)

            if mes == 12:
                fecha_termino = datetime(anio + 1, 1, 1)
            else:
                fecha_termino = datetime(anio, mes + 1, 1)

        # -------------------------------------------------
        # CONSULTA DE TICKETS
        #
        # Incluye:
        # 1. Tickets creados durante el período.
        # 2. Tickets con cambios de estado durante el período.
        # -------------------------------------------------

        filtro_creacion = and_(
            Ticket.FechaApertura >= fecha_inicio,
            Ticket.FechaApertura < fecha_termino,
        )

        filtro_historial = Ticket.historial_estados.any(
            and_(
                # La relación historial_estados está definida
                # mediante backref en TicketHistorialEstado.
                # Se utiliza la columna FechaCambio.
                # 
                # La clase relacionada se obtiene desde la relación.
                Ticket.historial_estados.property.mapper.class_.FechaCambio
                >= fecha_inicio,
                Ticket.historial_estados.property.mapper.class_.FechaCambio
                < fecha_termino,
            )
        )

        consulta = (
            Ticket.query
            .join(
                User,
                Ticket.UsuarioCreacion == User.IdUsuario
            )
            .filter(
                User.IdEmpresa == empresa.IdEmpresa
            )
            .filter(
                or_(
                    filtro_creacion,
                    filtro_historial,
                )
            )
        )

        # En informes semanales se incluyen todas las tareas de la empresa
        # dentro del período seleccionado, sin limitar por los grupos marcados.
        # La separación por grupo y profesional se realiza al construir Word.
        # En informes mensuales se conserva el filtro de grupos seleccionado.
        if tipo_informe == "mensual" and grupos_ids_int:
            consulta = consulta.filter(
                User.IdGrupo.in_(grupos_ids_int)
            )

        tickets = (
            consulta
            .distinct()
            .order_by(Ticket.FechaApertura.asc())
            .all()
        )


        for ticket in tickets:
            print(f"Ticket ID: {ticket.IdTicket}, FechaApertura: {ticket.FechaApertura}, UsuarioCreacion: {ticket.UsuarioCreacion}")


        # -------------------------------------------------
        # CARGAR PLANTILLA WORD
        # -------------------------------------------------

        plantilla = (
            Path(current_app.root_path)
            / "static"
            / "docs"
            / "template.docx"
        )

        if not plantilla.exists():
            raise FileNotFoundError(
                f"No se encontró la plantilla Word: {plantilla}"
            )

        documento = Document(str(plantilla))

        # -------------------------------------------------
        # VARIABLES DEL DOCUMENTO
        # -------------------------------------------------

        nombre_cliente = empresa.NombreEmpresa
        nombre_servicio = (
            getattr(empresa, "NombreServicio", None)
            or "NOMBRE DEL SERVICIO"
        )

        periodo = f"{mes:02d}/{anio}"
        if tipo_informe == "semanal":
            periodo += f" - Semana {numero_semana}"

        hito = obtener_hito(empresa, anio, mes)
       

        if tipo_informe == "mensual":
            tipo_informe_texto = "Mensual"
        else:
            if tipo_informe == "semanal":
                tipo_informe_texto = "Semanal"

        titulo = "Informe de Actividades " +  tipo_informe_texto  
                     
        reemplazos = {
            # Se admiten ambas variantes por si el marcador de Word
            # fue escrito con distinta capitalización.
            "%Hito%": hito,
            "%TipoInforme%": tipo_informe_texto,
            "%NombreServicio%": nombre_servicio,
            "%TituloInforme%": titulo + " - " + hito,
            "%Periodo%": periodo,
            "%FechaInicio%": formatear_fecha(fecha_inicio),
            "%FechaTermino%": formatear_fecha(
                fecha_termino - timedelta(days=1)
            ),
            "%NombreCliente%": nombre_cliente,
            "%Comentarios%": comentarios,
        }

        reemplazar_variables_documento(
            documento,
            reemplazos
        )

        # Reemplazar %logo% / %logocliente% con el BLOB de la empresa.
        reemplazar_logo_documento(
            documento,
            empresa.LogoEmpresa,
            getattr(empresa, "LogoMimeType", None)
        )

        # -------------------------------------------------
        # COMPLETAR TABLA DE ACTIVIDADES
        # -------------------------------------------------

     
        completar_tablas_por_profesional(
            documento,
            tickets,
            empresa)
 

        # -------------------------------------------------
        # GUARDAR Y CONVERTIR
        # -------------------------------------------------

        informe_id = uuid.uuid4().hex
        directorio = directorio_informes()

        archivo_word = directorio / f"{informe_id}.docx"

        documento.save(str(archivo_word))

        archivo_pdf = convertir_word_a_pdf(
            archivo_word,
            directorio
        )

        # -------------------------------------------------
        # GUARDAR METADATOS
        # -------------------------------------------------

        metadata = {
            "informe_id": informe_id,
            "tipo_informe": tipo_informe,
            "empresa_id": empresa.IdEmpresa,
            "archivo_word": archivo_word.name,
            "archivo_pdf": archivo_pdf.name,
            "anio": anio,
            "mes": mes,
            "semana": int(semana) if semana else None,
            "fecha_inicio": fecha_inicio.isoformat(),
            "fecha_termino_exclusiva": fecha_termino.isoformat(),
            "fecha_generacion": datetime.now().isoformat(),
        }

        archivo_metadata = directorio / f"{informe_id}.json"

        with archivo_metadata.open("w", encoding="utf-8") as f:
            json.dump(metadata, f, ensure_ascii=False, indent=4)

        # El nuevo informe ya existe y está completo; ahora se eliminan
        # los archivos Word/PDF/metadatos de generaciones anteriores.
        eliminar_informes_anteriores(
            directorio,
            informe_id
        )

        return jsonify({
            "mensaje": "Informe generado correctamente.",
            "preview_url": url_for(
                "informes.vista_previa",
                informe_id=informe_id
            ),
            "download_url": url_for(
                "informes.descargar_informe",
                informe_id=informe_id
            ),
            "cantidad_tickets": len(tickets),
        })

    except ValueError as error:
        return jsonify({
            "error": str(error)
        }), 400

    except Exception as error:
        current_app.logger.exception(
            "Error al generar informe"
        )

        return jsonify({
            "error": str(error)
        }), 500


@informes_bp.get("/informes/preview/<informe_id>")
@login_required
@admin_required
def vista_previa(informe_id):

    metadata = obtener_archivo_metadata(informe_id)

    archivo = (
        directorio_informes()
        / metadata["archivo_pdf"]
    )

    if not archivo.exists():
        abort(404)

    return send_file(
        archivo,
        mimetype="application/pdf",
        as_attachment=False,
        download_name="vista_previa_informe.pdf",
    )


@informes_bp.get("/informes/download/<informe_id>")
@login_required
@admin_required
def descargar_informe(informe_id):

    metadata = obtener_archivo_metadata(informe_id)

    archivo = (
        directorio_informes()
        / metadata["archivo_word"]
    )

    if not archivo.exists():
        abort(404)

    return send_file(
        archivo,
        mimetype=(
            "application/vnd.openxmlformats-officedocument."
            "wordprocessingml.document"
        ),
        as_attachment=True,
        download_name="informe.docx",
    )
