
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
from docx.oxml.ns import qn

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


def eliminar_informes_anteriores(directorio, informe_actual_id):
    """
    Elimina los archivos de informes anteriores una vez que el nuevo
    informe ya fue generado correctamente.

    Se conservan únicamente los tres archivos del informe actual:
    DOCX, PDF y JSON de metadatos.
    """
    extensiones_informes = {".docx", ".pdf", ".json"}

    for archivo in directorio.iterdir():
        if not archivo.is_file():
            continue

        if archivo.suffix.lower() not in extensiones_informes:
            continue

        if archivo.stem == informe_actual_id:
            continue

        try:
            archivo.unlink()
        except OSError as error:
            current_app.logger.warning(
                "No se pudo eliminar el archivo de informe anterior %s: %s",
                archivo,
                error,
            )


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
    Reemplaza marcadores aunque Word los haya dividido entre varios runs.
    """
    texto_original = parrafo.text or ""
    if not texto_original:
        return

    texto = texto_original
    for variable, valor in reemplazos.items():
        texto = texto.replace(variable, str(valor or ""))

    if texto == texto_original:
        return

    if parrafo.runs:
        parrafo.runs[0].text = texto
        for run in parrafo.runs[1:]:
            run.text = ""
    else:
        parrafo.add_run(texto)


def reemplazar_en_contenedor(contenedor, reemplazos):
    """
    Reemplaza únicamente los marcadores encontrados dentro de cada párrafo.
    Conserva el resto del texto del párrafo y los nodos de texto no afectados,
    incluso cuando el marcador está dividido entre varios runs de Word.
    """
    elemento = contenedor._element

    for parrafo_xml in elemento.iter(qn("w:p")):
        nodos_texto = list(parrafo_xml.iter(qn("w:t")))
        if not nodos_texto:
            continue

        for marcador, valor in reemplazos.items():
            sustitucion = str(valor or "")

            # Repetir hasta reemplazar todas las apariciones del marcador
            # dentro de este párrafo.
            while True:
                textos = [nodo.text or "" for nodo in nodos_texto]
                texto_completo = "".join(textos)
                posicion = texto_completo.find(marcador)

                if posicion < 0:
                    break

                fin = posicion + len(marcador)
                acumulado = 0
                indice_inicio = indice_fin = None
                offset_inicio = offset_fin = 0

                for indice, texto_nodo in enumerate(textos):
                    siguiente = acumulado + len(texto_nodo)

                    if indice_inicio is None and posicion < siguiente:
                        indice_inicio = indice
                        offset_inicio = posicion - acumulado

                    if fin <= siguiente:
                        indice_fin = indice
                        offset_fin = fin - acumulado
                        break

                    acumulado = siguiente

                if indice_inicio is None or indice_fin is None:
                    break

                if indice_inicio == indice_fin:
                    texto_nodo = textos[indice_inicio]
                    nodos_texto[indice_inicio].text = (
                        texto_nodo[:offset_inicio]
                        + sustitucion
                        + texto_nodo[offset_fin:]
                    )
                else:
                    texto_inicio = textos[indice_inicio]
                    texto_fin = textos[indice_fin]

                    # El texto anterior al marcador permanece en su run.
                    # La sustitución ocupa el lugar del marcador.
                    nodos_texto[indice_inicio].text = (
                        texto_inicio[:offset_inicio] + sustitucion
                    )

                    # Solo se vacían los nodos que contenían el interior
                    # del marcador; el texto posterior se conserva.
                    for indice in range(indice_inicio + 1, indice_fin):
                        nodos_texto[indice].text = ""

                    nodos_texto[indice_fin].text = texto_fin[offset_fin:]

                nodos_texto[0].set(
                    "{http://www.w3.org/XML/1998/namespace}space",
                    "preserve"
                )


def reemplazar_variables_documento(documento, reemplazos):
    """
    Reemplaza todas las apariciones de cada marcador en el documento:
    cuerpo, tablas, cuadros de texto, encabezados y pies de página
    normales, de primera página y de páginas pares.
    """
    contenedores_procesados = set()

    def procesar(contenedor):
        elemento = contenedor._element
        identificador = id(elemento)

        if identificador in contenedores_procesados:
            return

        contenedores_procesados.add(identificador)
        reemplazar_en_contenedor(contenedor, reemplazos)

    # Cuerpo completo: párrafos, tablas y contenido XML anidado.
    procesar(documento)

    for seccion in documento.sections:
        procesar(seccion.header)
        procesar(seccion.footer)
        procesar(seccion.first_page_header)
        procesar(seccion.first_page_footer)
        procesar(seccion.even_page_header)
        procesar(seccion.even_page_footer)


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
        tipo_informe = request.form.get("tipo_informe", "mensual").strip().lower()
        comentarios = request.form.get("comentarios", "")

        if tipo_informe not in {"mensual", "semanal"}:
            return jsonify({
                "error": "El tipo de informe seleccionado no es válido."
            }), 400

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
        print(nombre_cliente)
        # Campo no confirmado en el modelo Empresa.
        # Si no existe NombreServicio, utiliza NombreEmpresa.
        nombre_servicio = "NOMBRE DEL SERVICIO"

        periodo = f"{mes:02d}/{anio}"

        reemplazos = {
            # Se admiten ambas variantes por si el marcador de Word
            # fue escrito con distinta capitalización.
            "%TipoInforme%": tipo_informe,
            "%NombreServicio%": nombre_servicio,
            "%TituloInforme%": "Informe de Gestión de Tickets",
            "%Periodo%": periodo,
            "%FechaInicio%": formatear_fecha(fecha_inicio),
            "%FechaTermino%": formatear_fecha(
                fecha_termino - timedelta(days=1)
            ),
            "%Cliente%": nombre_cliente,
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
            "tipo_informe": tipo_informe,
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
