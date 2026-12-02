
import json
import shutil
import subprocess
import unicodedata
import uuid

from copy import deepcopy
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path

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

from models import db
from models.company import Empresa
from models.ticket import Ticket
from models.user import User


informes_bp = Blueprint("informes", __name__)


# ---------------------------------------------------------
# AUTORIZACIÓN
# ---------------------------------------------------------




def admin_required(view):
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if not (current_user.EsAdministrador or current_user.EsCliente):
            abort(403)

        return view(*args, **kwargs)

    return wrapped_view


# ---------------------------------------------------------
# DIRECTORIOS Y ARCHIVOS
# ---------------------------------------------------------

def directorio_informes():
    """
    Directorio persistente donde se almacenan los documentos
    Word y PDF generados.
    """
    directorio = Path(current_app.instance_path) / "informes_generados"
    directorio.mkdir(parents=True, exist_ok=True)
    return directorio


def obtener_archivo_metadata(informe_id):
    """
    Recupera los metadatos de un informe generado.
    """
    if not informe_id or not informe_id.isalnum():
        abort(404)

    archivo = directorio_informes() / f"{informe_id}.json"

    if not archivo.exists():
        abort(404)

    with archivo.open("r", encoding="utf-8") as f:
        metadata = json.load(f)

    # Un cliente solo puede acceder a informes de su empresa.
    if current_user.EsCliente:
        if str(metadata.get("empresa_id")) != str(current_user.IdEmpresa):
            abort(403)

    return metadata


# ---------------------------------------------------------
# REEMPLAZO DE VARIABLES EN WORD
# ---------------------------------------------------------

def reemplazar_en_parrafo(parrafo, reemplazos):
    """
    Reemplaza variables aunque Word las haya dividido
    entre distintos runs.
    """
    texto = parrafo.text

    if not texto:
        return

    texto_original = texto

    for variable, valor in reemplazos.items():
        texto = texto.replace(variable, str(valor or ""))

    if texto != texto_original:
        if parrafo.runs:
            parrafo.runs[0].text = texto

            for run in parrafo.runs[1:]:
                run.text = ""
        else:
            parrafo.add_run(texto)


def reemplazar_en_contenedor(contenedor, reemplazos):
    """
    Recorre párrafos, tablas y tablas anidadas.
    """
    for parrafo in contenedor.paragraphs:
        reemplazar_en_parrafo(parrafo, reemplazos)

    for tabla in contenedor.tables:
        for fila in tabla.rows:
            for celda in fila.cells:
                reemplazar_en_contenedor(celda, reemplazos)


def reemplazar_variables_documento(documento, reemplazos):
    reemplazar_en_contenedor(documento, reemplazos)

    for seccion in documento.sections:
        reemplazar_en_contenedor(seccion.header, reemplazos)
        reemplazar_en_contenedor(seccion.footer, reemplazos)


# ---------------------------------------------------------
# TABLA DE ACTIVIDADES
# ---------------------------------------------------------

def normalizar_texto(texto):
    texto = unicodedata.normalize("NFD", texto or "")
    texto = "".join(
        caracter for caracter in texto
        if unicodedata.category(caracter) != "Mn"
    )

    return " ".join(texto.casefold().split())



def buscar_tabla_actividades(documento):
    encabezados_requeridos = {
        "fecha inicio",
        "fecha termino",
        "tipo",
        "actividad",
        "descripcion detallada",
        "estado",
        "tiempo estimado",
    }

    for tabla in documento.tables:
        for indice_fila, fila in enumerate(tabla.rows):

            encabezados = {
                normalizar_texto(celda.text)
                for celda in fila.cells
            }

            if encabezados_requeridos.issubset(encabezados):
                return tabla, indice_fila

    return None, None



def formatear_fecha(fecha):
    if not fecha:
        return ""

    return fecha.strftime("%d-%m-%Y")


def formatear_horas(horas):
    if horas is None:
        return ""

    return str(horas)




def completar_tabla_actividades(documento, tickets):

    tabla, indice_encabezado = buscar_tabla_actividades(documento)

    if tabla is None:
        raise ValueError(
            "No se encontró la tabla de actividades "
            "con sus siete encabezados."
        )

    indice_modelo = indice_encabezado + 1

    if indice_modelo >= len(tabla.rows):
        raise ValueError(
            "La plantilla no contiene una fila modelo "
            "para insertar las actividades."
        )

    # Guardar la fila modelo conservando su formato.
    fila_modelo_xml = deepcopy(tabla.rows[indice_modelo]._tr)

    # Eliminar las filas posteriores al encabezado.
    for fila in list(tabla.rows[indice_modelo:]):
        tabla._tbl.remove(fila._tr)

    # Punto de inserción inicial: encabezado.
    fila_anterior_xml = tabla.rows[indice_encabezado]._tr

    for indice_ticket, ticket in enumerate(tickets):

        # Clonar la fila modelo.
        nueva_fila_xml = deepcopy(fila_modelo_xml)

        # Insertar después de la última fila agregada.
        fila_anterior_xml.addnext(nueva_fila_xml)
        fila_anterior_xml = nueva_fila_xml

        # Obtener la fila recién insertada mediante su índice.
        nueva_fila = tabla.rows[indice_encabezado + 1 + indice_ticket]

        valores = [
            formatear_fecha(ticket.FechaApertura),
            formatear_fecha(ticket.FechaCierre),
            ticket.tipo_ticket.NombreTipo if ticket.tipo_ticket else "",
            ticket.Titulo or "",
            ticket.Descripcion or "",
            ticket.Estado or "",
            formatear_horas(ticket.TotalHH),
        ]

        if len(nueva_fila.cells) != 7:
            raise ValueError(
                "La fila de actividades no contiene siete columnas."
            )

        for indice, valor in enumerate(valores):
            nueva_fila.cells[indice].text = str(valor or "")




# ---------------------------------------------------------
# GENERACIÓN DEL PDF PARA VISTA PREVIA
# ---------------------------------------------------------

def obtener_ejecutable_libreoffice():
    """
    Busca LibreOffice en el PATH y en las rutas habituales de Windows.
    También contempla instalaciones Linux para el futuro despliegue.
    """
    posibles_rutas = [
        shutil.which("soffice"),
        shutil.which("libreoffice"),
        r"C:\\Program Files\\LibreOffice\\program\\soffice.exe",
        r"C:\\Program Files (x86)\\LibreOffice\\program\\soffice.exe",
        "/usr/bin/libreoffice",
        "/usr/bin/soffice",
        "/snap/bin/libreoffice",
    ]

    for ruta in posibles_rutas:
        if ruta and Path(ruta).is_file():
            return str(ruta)

    raise RuntimeError(
        "No se encontró LibreOffice. Se buscó en el PATH y en las rutas "
        "habituales de Windows/Linux. Verifica la instalación o configura "
        "la ruta del ejecutable en obtener_ejecutable_libreoffice()."
    )


def convertir_word_a_pdf(archivo_word, directorio):
    """
    Convierte el DOCX a PDF mediante LibreOffice en modo headless.
    Busca soffice/libreoffice en el PATH y en las rutas habituales de Windows.
    """
    libreoffice = obtener_ejecutable_libreoffice()

    resultado = subprocess.run(
        [
            libreoffice,
            "--headless",
            "--convert-to",
            "pdf",
            "--outdir",
            str(directorio),
            str(archivo_word),
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )

    archivo_pdf = directorio / f"{archivo_word.stem}.pdf"

    if resultado.returncode != 0 or not archivo_pdf.exists():
        detalle = resultado.stderr or resultado.stdout or "Sin detalle del proceso."
        raise RuntimeError(
            "No fue posible convertir el informe a PDF. " + detalle
        )

    return archivo_pdf


# ---------------------------------------------------------
# PÁGINA PRINCIPAL
# ---------------------------------------------------------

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


# ---------------------------------------------------------
# GENERAR INFORME WORD Y PDF
# ---------------------------------------------------------

@informes_bp.post("/informes/generar")
@login_required
@admin_required
def generar_informe():

    try:
        empresa_id = request.form.get("empresa_id", "").strip()
        grupos_ids = request.form.getlist("grupo_ids")
        anio = int(request.form.get("anio"))
        mes = int(request.form.get("mes"))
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

        # Si se seleccionaron grupos, limitar los tickets
        # a los profesionales pertenecientes a esos grupos.
        if grupos_ids_int:
            consulta = consulta.filter(
                User.IdGrupo.in_(grupos_ids_int)
            )

        tickets = (
            consulta
            .distinct()
            .order_by(Ticket.FechaApertura.asc())
            .all()
        )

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

        # Campo no confirmado en el modelo Empresa.
        # Si no existe NombreServicio, utiliza NombreEmpresa.
        nombre_servicio = "NOMBRE DEL SERVICIO"

        periodo = f"{mes:02d}/{anio}"

        reemplazos = {
            "%TipoInforme%": "Informe Mensual",
            "%NombreServicio%": nombre_servicio,
            "%TituloInforme%": "Informe de Gestión de Tickets",
            "%Titulo Informe%": "Informe de Gestión de Tickets",
            "%Periodo%": periodo,
            "%Fecha Inicio%": formatear_fecha(fecha_inicio),
            "%Fecha Término%": formatear_fecha(
                fecha_termino - timedelta(days=1)
            ),
            "%FechaInicio%": formatear_fecha(fecha_inicio),
            "%FechaTermino%": formatear_fecha(
                fecha_termino - timedelta(days=1)
            ),
            "%NombreCliente%": nombre_cliente,
            "%Comentarios%": comentarios,
            "%logo cliente%": "",
        }

        reemplazar_variables_documento(
            documento,
            reemplazos
        )

        # -------------------------------------------------
        # COMPLETAR TABLA DE ACTIVIDADES
        # -------------------------------------------------

        completar_tabla_actividades(
            documento,
            tickets
        )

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
            "empresa_id": empresa.IdEmpresa,
            "archivo_word": archivo_word.name,
            "archivo_pdf": archivo_pdf.name,
            "anio": anio,
            "mes": mes,
            "fecha_generacion": datetime.now().isoformat(),
        }

        archivo_metadata = directorio / f"{informe_id}.json"

        with archivo_metadata.open("w", encoding="utf-8") as f:
            json.dump(metadata, f, ensure_ascii=False, indent=4)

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


# ---------------------------------------------------------
# VISTA PREVIA PDF
# ---------------------------------------------------------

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


# ---------------------------------------------------------
# DESCARGAR WORD
# ---------------------------------------------------------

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
