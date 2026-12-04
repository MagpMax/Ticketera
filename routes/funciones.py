"""
Funciones auxiliares para el módulo de informes.

Este archivo concentra operaciones de archivos, Word, logos,
tablas de actividades y conversión a PDF.
"""

import json
import shutil
import subprocess
import unicodedata
from copy import deepcopy
from pathlib import Path
from io import BytesIO

from PIL import Image

from flask import abort, current_app
from flask_login import current_user

from docx.table import Table
from docx.text.paragraph import Paragraph
from docx.shared import Cm, Pt
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

from models.user import User


def tipoTicketAcotado(tipo_ticket) -> str:
    """
    Devuelve el nombre del tipo de ticket, abreviando REQUERIMIENTO
    como REQ y limitando el resultado a 20 caracteres.

    Acepta tanto el objeto TipoTicket como un texto.
    """
    if not tipo_ticket:
        return ""

    nombre = getattr(tipo_ticket, "NombreTipo", tipo_ticket)
    nombre = str(nombre or "").strip()

    if not nombre:
        return ""

    if nombre.casefold() == "requerimiento":
        return "REQ"

    return nombre[:20]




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


def obtener_hito(empresa, anio, mes) -> str: 
    """
    Calcula el hito mensual desde la fecha de inicio del servicio.
    El mes de inicio corresponde al Hito 0.
    """

    fecha_inicio = empresa.FechaInicio

    if not fecha_inicio:
        return ""

    diferencia_meses = (
        (anio - fecha_inicio.year) * 12
        + (mes - fecha_inicio.month)
    )

    if diferencia_meses < 0:
        return ""

    return f"Hito N° {diferencia_meses}"

def reemplazar_logo_documento(documento, logo_blob, logo_mime_type=None):
    """
    Reemplaza %logo% y %logo2% sin eliminar imágenes existentes.

    Formatos admitidos: PNG, JPG y JPEG.
    No utiliza dependencias externas para convertir SVG.
    """

    marcadores = {
        "%logo%": (Cm(4.62), Cm(2.21)),
        "%logo2%": (Cm(2.80), Cm(1.60)),
    }

    imagen = None

    if logo_blob:
        contenido = bytes(logo_blob)
        mime = (logo_mime_type or "").lower().strip()

        # Detectar SVG por MIME o contenido
        if (
            mime == "image/svg+xml"
            or b"<svg" in contenido[:1000].lower()
        ):
            raise ValueError(
                "El logo está en formato SVG. "
                "Debes cargarlo en PNG o JPG para insertarlo en Word."
            )

        try:
            # Pillow valida el formato de imagen.
            with Image.open(BytesIO(contenido)) as img:
                formato = img.format

                if formato not in ("PNG", "JPEG"):
                    raise ValueError(
                        f"Formato de logo no compatible: {formato}"
                    )

                ancho_original, alto_original = img.size

                if ancho_original <= 0 or alto_original <= 0:
                    raise ValueError("Dimensiones de imagen inválidas.")

            imagen = BytesIO(contenido)

        except ValueError:
            raise
        except Exception as error:
            raise ValueError(
                f"No fue posible leer el archivo del logo: {error}"
            ) from error

    contenedores = [documento]

    for seccion in documento.sections:
        contenedores.extend([
            seccion.header,
            seccion.footer,
            seccion.first_page_header,
            seccion.first_page_footer,
            seccion.even_page_header,
            seccion.even_page_footer,
        ])

    procesados = set()

    for contenedor in contenedores:
        elemento = contenedor._element

        if id(elemento) in procesados:
            continue

        procesados.add(id(elemento))

        for parrafo_xml in list(elemento.iter(qn("w:p"))):
            parrafo = Paragraph(parrafo_xml, contenedor)

            runs = list(parrafo.runs)

            if not runs:
                continue

            for marcador, (ancho_maximo, alto_maximo) in marcadores.items():

                texto_runs = "".join(run.text or "" for run in runs)

                if marcador not in texto_runs:
                    continue

                posicion = texto_runs.find(marcador)

                inicio = 0
                run_inicio = None
                offset_inicio = 0
                run_fin = None
                offset_fin = 0

                for i, run in enumerate(runs):
                    longitud = len(run.text or "")

                    if (
                        run_inicio is None
                        and inicio <= posicion < inicio + longitud
                    ):
                        run_inicio = i
                        offset_inicio = posicion - inicio

                    if (
                        run_inicio is not None
                        and inicio < posicion + len(marcador)
                        <= inicio + longitud
                    ):
                        run_fin = i
                        offset_fin = posicion + len(marcador) - inicio
                        break

                    inicio += longitud

                if run_inicio is None or run_fin is None:
                    continue

                run_primero = runs[run_inicio]
                run_ultimo = runs[run_fin]

                texto_antes = (
                    (run_primero.text or "")[:offset_inicio]
                )

                texto_despues = (
                    (run_ultimo.text or "")[offset_fin:]
                )

                run_primero.text = texto_antes

                if imagen is not None:

                    imagen.seek(0)

                    escala = min(
                        ancho_maximo / ancho_original,
                        alto_maximo / alto_original
                    )

                    ancho_final = int(ancho_original * escala)
                    alto_final = int(alto_original * escala)

                    imagen.seek(0)

                    nuevo_run = parrafo.add_run()

                    nuevo_run.add_picture(
                        imagen,
                        width=ancho_final,
                        height=alto_final
                    )

                    run_primero._r.addnext(nuevo_run._r)

                    if marcador == "%logo2%":

                        parrafo.alignment = WD_ALIGN_PARAGRAPH.RIGHT

                        parrafo.paragraph_format.space_before = Pt(0)
                        parrafo.paragraph_format.space_after = Pt(0)
                        parrafo.paragraph_format.line_spacing = 1

                if run_inicio == run_fin:
                    run_ultimo.text = texto_antes + texto_despues

                else:
                    run_primero.text = texto_antes

                    for i in range(run_inicio + 1, run_fin):
                        runs[i].text = ""

                    run_ultimo.text = texto_despues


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


def establecer_texto_celda(celda, valor):
    """
    Cambia el texto de una celda conservando el formato del primer run,
    el estilo de párrafo y el formato de celda de la fila modelo.
    """
    texto = str(valor or "")

    if celda.paragraphs:
        parrafo = celda.paragraphs[0]
    else:
        parrafo = celda.add_paragraph()

    if parrafo.runs:
        parrafo.runs[0].text = texto
        for run in parrafo.runs[1:]:
            run.text = ""
    else:
        parrafo.add_run(texto)

    # Vaciar texto de párrafos adicionales sin eliminarlos ni alterar
    # sus propiedades de formato.
    for parrafo_extra in celda.paragraphs[1:]:
        for run in parrafo_extra.runs:
            run.text = ""


def completar_filas_tabla(tabla, indice_encabezado, tickets):
    """Completa una tabla clonada conservando la fila modelo de Word."""
    indice_modelo = indice_encabezado + 1

    if indice_modelo >= len(tabla.rows):
        raise ValueError(
            "La plantilla no contiene una fila modelo "
            "para insertar las actividades."
        )

    fila_modelo_xml = deepcopy(tabla.rows[indice_modelo]._tr)

    # Quitar las filas de datos originales, conservando encabezado y modelo.
    for fila in list(tabla.rows[indice_modelo:]):
        tabla._tbl.remove(fila._tr)

    fila_anterior_xml = tabla.rows[indice_encabezado]._tr

    for ticket in tickets:
        nueva_fila_xml = deepcopy(fila_modelo_xml)
        fila_anterior_xml.addnext(nueva_fila_xml)
        fila_anterior_xml = nueva_fila_xml

        nueva_fila = tabla.rows[-1]
        valores = [
            formatear_fecha(ticket.FechaApertura),
            formatear_fecha(ticket.FechaCierre),
            tipoTicketAcotado(ticket.tipo_ticket),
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
            establecer_texto_celda(nueva_fila.cells[indice], valor)


def completar_tabla_actividades(documento, tickets):
    """Comportamiento de la tabla única utilizado por los informes mensuales."""
    tabla, indice_encabezado = buscar_tabla_actividades(documento)

    if tabla is None:
        raise ValueError(
            "No se encontró la tabla de actividades "
            "con sus siete encabezados."
        )

    completar_filas_tabla(tabla, indice_encabezado, tickets)


def completar_tablas_por_profesional(documento, tickets, empresa):
    """
    Genera una tabla independiente por profesional, ordenada por grupo
    de trabajo y profesional.

    Cada tabla se clona desde la tabla modelo de la plantilla, conservando
    su estructura, bordes, anchos, sombreado y estilos de destino.

    Los marcadores %GrupoTrabajo% y %Profesional% se sustituyen en cada copia.
    Se inserta un espacio visual de 12 puntos entre tablas.
    """

    # -------------------------------------------------
    # LOCALIZAR TABLA MODELO
    # -------------------------------------------------

    tabla_modelo, indice_encabezado = buscar_tabla_actividades(documento)

    if tabla_modelo is None:
        raise ValueError(
            "No se encontró la tabla de actividades "
            "con sus siete encabezados."
        )

    indice_fila_modelo = indice_encabezado + 1

    if indice_fila_modelo >= len(tabla_modelo.rows):
        raise ValueError(
            "La plantilla no contiene una fila modelo "
            "para insertar las actividades."
        )

    # -------------------------------------------------
    # OBTENER USUARIOS Y GRUPOS
    # -------------------------------------------------

    ids_usuarios = {
        ticket.UsuarioCreacion
        for ticket in tickets
        if ticket.UsuarioCreacion is not None
    }

    usuarios = {}
    if ids_usuarios:
        usuarios = {
            usuario.IdUsuario: usuario
            for usuario in User.query.filter(
                User.IdUsuario.in_(ids_usuarios)
            ).all()
        }

    nombres_grupos = {
        grupo.IdGrupo: grupo.NombreGrupo
        for grupo in empresa.grupos
    }

    # -------------------------------------------------
    # AGRUPAR TICKETS POR GRUPO Y PROFESIONAL
    # -------------------------------------------------

    grupos_profesionales = {}

    for ticket in tickets:
        usuario = usuarios.get(ticket.UsuarioCreacion)

        if usuario is None:
            nombre_profesional = "Profesional no identificado"
            id_grupo = None
            id_usuario = ticket.UsuarioCreacion
        else:
            nombre_profesional = (
                getattr(usuario, "Usuario", None)
                or str(usuario.IdUsuario)
            )
            id_grupo = getattr(usuario, "IdGrupo", None)
            id_usuario = usuario.IdUsuario

        clave = (id_grupo, id_usuario)

        if clave not in grupos_profesionales:
            grupos_profesionales[clave] = {
                "id_grupo": id_grupo,
                "grupo": nombres_grupos.get(
                    id_grupo,
                    "Grupo no asignado"
                ),
                "profesional": nombre_profesional,
                "tickets": [],
            }

        grupos_profesionales[clave]["tickets"].append(ticket)

    if not grupos_profesionales:
        grupos_profesionales[(None, None)] = {
            "id_grupo": None,
            "grupo": "Sin grupo asignado",
            "profesional": "Sin profesional asignado",
            "tickets": [],
        }

    # -------------------------------------------------
    # ORDENAR POR GRUPO Y PROFESIONAL
    # -------------------------------------------------

    grupos_ordenados = sorted(
        grupos_profesionales.values(),
        key=lambda datos: (
            (datos["grupo"] or "").casefold(),
            (datos["profesional"] or "").casefold(),
        ),
    )

    # -------------------------------------------------
    # CLONAR E INSERTAR LAS TABLAS
    # -------------------------------------------------

    tabla_original_xml = tabla_modelo._tbl
    ultima_tabla_xml = tabla_original_xml

    for indice, datos in enumerate(grupos_ordenados):
        # Clonar siempre desde la tabla original para mantener
        # el formato de destino, sin heredar cambios de otra copia.
        nueva_tabla_xml = deepcopy(tabla_original_xml)

        if indice > 0:
            # Párrafo separador entre la tabla anterior y la nueva.
            parrafo_espacio = OxmlElement("w:p")
            propiedades = OxmlElement("w:pPr")
            espaciado = OxmlElement("w:spacing")

            # 12 puntos = 240 twips.
            # Línea exacta de 1 punto para que el párrafo vacío
            # no agregue una altura adicional impredecible.
            espaciado.set(qn("w:before"), "0")
            espaciado.set(qn("w:after"), "240")
            espaciado.set(qn("w:line"), "20")
            espaciado.set(qn("w:lineRule"), "exact")

            propiedades.append(espaciado)
            parrafo_espacio.append(propiedades)

            ultima_tabla_xml.addnext(parrafo_espacio)
            parrafo_espacio.addnext(nueva_tabla_xml)
        else:
            # Primera tabla: sin espacio previo.
            ultima_tabla_xml.addnext(nueva_tabla_xml)

        ultima_tabla_xml = nueva_tabla_xml

        nueva_tabla = Table(nueva_tabla_xml, documento)

        # Reemplazar los marcadores solamente en esta copia.
        reemplazar_en_contenedor(
            nueva_tabla,
            {
                "%GrupoTrabajo%": datos["grupo"],
                "%Profesional%": datos["profesional"],
            }
        )

        # Completar las actividades conservando la fila modelo.
        completar_filas_tabla(
            nueva_tabla,
            indice_encabezado,
            datos["tickets"],
        )

    # -------------------------------------------------
    # ELIMINAR LA TABLA MODELO ORIGINAL
    # -------------------------------------------------

    tabla_original_xml.getparent().remove(tabla_original_xml)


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
