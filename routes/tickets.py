import csv
import io
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from io import BytesIO
from flask import jsonify
from flask_login import login_required
from models import db
from models.ticket import Ticket
from models.ticket_historial import TicketHistorialEstado


from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    render_template,
    request,
    redirect,
    url_for,
    flash,
    Response,
    send_file
)

from flask_login import (
    login_required,
    current_user
)
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import contains_eager, joinedload
from openpyxl import Workbook
from openpyxl.styles import Font

from models.ticket import Ticket
from models.ticket_historial import TicketHistorialEstado
from models import db
from models.company import Empresa
from models.tipo_ticket import TipoTicket
from models.sla import SlaConfig, TIPOS_SLA
from models.user import User

ticket_bp = Blueprint(
    "tickets",
    __name__
)

ESTADOS_EDITABLES = {"Abierto", "En Progreso"}
ESTADOS_VALIDOS = ("Abierto", "En Progreso", "Cerrado")
TICKETS_POR_PAGINA = 10
CAMPOS_TICKET = (
    "fecha_apertura",
    "fecha_cierre",
    "titulo",
    "descripcion",
    "total_hh",
    "tipo_ticket",
    "estado"
)

ORDENES_TICKET = {
    "id": Ticket.IdTicket,
    "usuario": User.Usuario,
    "empresa": Empresa.NombreEmpresa,
    "titulo": Ticket.Titulo,
    "descripcion": Ticket.Descripcion,
    "tipo": TipoTicket.NombreTipo,
    "apertura": Ticket.FechaApertura,
    "cierre": Ticket.FechaCierre,
    "estado": Ticket.Estado,
    "total_hh": Ticket.TotalHH
}


def _rangos_horario_sla(sla):
    rangos = []
    if sla.LunesJuevesActivo:
        rangos.append((
            {0, 1, 2, 3},
            datetime.strptime(sla.LunesJuevesHoraInicio, "%H:%M").time(),
            datetime.strptime(sla.LunesJuevesHoraFin, "%H:%M").time()
        ))
    if sla.ViernesActivo:
        rangos.append((
            {4},
            datetime.strptime(sla.ViernesHoraInicio, "%H:%M").time(),
            datetime.strptime(sla.ViernesHoraFin, "%H:%M").time()
        ))
    return rangos


def _ventanas_sla(sla, primer_dia, ultimo_dia):
    rangos = _rangos_horario_sla(sla)
    ventanas = []
    dia = primer_dia
    while dia <= ultimo_dia:
        for dias, hora_inicio, hora_fin in rangos:
            if dia.weekday() not in dias or hora_inicio == hora_fin:
                continue

            inicio_ventana = datetime.combine(dia, hora_inicio)
            cruza_medianoche = hora_fin <= hora_inicio
            fin_dia = dia + timedelta(days=1 if cruza_medianoche else 0)
            fin_ventana = datetime.combine(fin_dia, hora_fin)

            # El viernes puede extenderse hasta medianoche, pero no al sábado.
            if dia.weekday() == 4 and cruza_medianoche:
                fin_ventana = datetime.combine(
                    dia + timedelta(days=1),
                    datetime.min.time()
                )
            ventanas.append((inicio_ventana, fin_ventana))
        dia += timedelta(days=1)
    return ventanas


def esta_en_horario_sla(dt, sla):
    if sla.Es24x7:
        return True

    return any(
        inicio <= dt < fin
        for inicio, fin in _ventanas_sla(
            sla,
            dt.date() - timedelta(days=1),
            dt.date()
        )
    )


def _segundos_efectivos_sla(inicio, fin, sla):
    if fin <= inicio:
        return 0
    if sla.Es24x7:
        return (fin - inicio).total_seconds()

    ventanas = _ventanas_sla(
        sla,
        inicio.date() - timedelta(days=1),
        fin.date()
    )
    tramos = []
    for inicio_ventana, fin_ventana in ventanas:
        tramo_inicio = max(inicio, inicio_ventana)
        tramo_fin = min(fin, fin_ventana)
        if tramo_fin > tramo_inicio:
            tramos.append((tramo_inicio, tramo_fin))

    tramos.sort()
    segundos_efectivos = 0
    fin_tramo_anterior = None
    for tramo_inicio, tramo_fin in tramos:
        inicio_sin_solapamiento = (
            max(tramo_inicio, fin_tramo_anterior)
            if fin_tramo_anterior is not None
            else tramo_inicio
        )
        if tramo_fin > inicio_sin_solapamiento:
            segundos_efectivos += (
                tramo_fin - inicio_sin_solapamiento
            ).total_seconds()
        fin_tramo_anterior = max(
            fin_tramo_anterior or tramo_fin,
            tramo_fin
        )
    return segundos_efectivos


def _segundos_restantes_sla(ticket, ahora):
    sla = ticket.sla_config
    if (
        sla is None
        or ticket.FechaEnProgreso is None
        or sla.TiempoRespuestaMinutos <= 0
    ):
        return None

    segundos_transcurridos = _segundos_efectivos_sla(
        ticket.FechaEnProgreso,
        ahora,
        sla
    )
    return sla.TiempoRespuestaMinutos * 60 - segundos_transcurridos


def _aplicar_orden_tickets(consulta, clave, direccion):
    clave = clave if clave in ORDENES_TICKET else "id"
    direccion = direccion if direccion in ("asc", "desc") else "desc"

    if clave == "empresa" and not current_user.EsAdministrador:
        clave = "id"
    if clave == "usuario" and not (
        current_user.EsAdministrador or current_user.EsCliente
    ):
        clave = "id"

    if clave == "tipo":
        consulta = consulta.outerjoin(Ticket.tipo_ticket)

    columna = ORDENES_TICKET[clave]
    if clave in {
        "usuario",
        "empresa",
        "titulo",
        "descripcion",
        "tipo",
        "estado"
    }:
        columna = func.lower(columna)

    orden = columna.asc() if direccion == "asc" else columna.desc()
    orden_secundario = (
        Ticket.IdTicket.asc()
        if direccion == "asc"
        else Ticket.IdTicket.desc()
    )
    return consulta.order_by(orden, orden_secundario), clave, direccion


def _resolver_sla(usuario, tipo_ticket):
    if (
        usuario is None
        or not usuario.IdEmpresa
        or not usuario.IdGrupo
        or usuario.empresa is None
        or not any(grupo.IdGrupo == usuario.IdGrupo for grupo in usuario.empresa.grupos)
    ):
        return None
    configuraciones = SlaConfig.query.filter_by(
        IdEmpresa=usuario.IdEmpresa,
        IdGrupo=usuario.IdGrupo,
        IdTipoTicket=tipo_ticket.IdTipoTicket,
        Activo=True
    ).all()
    prioridad = {"ALTO": 0, "MEDIO": 1, "BAJO": 2}
    return min(configuraciones, key=lambda item: prioridad[item.TipoSla]) if configuraciones else None


def _asociar_sla_al_ticket(ticket, usuario, tipo_ticket):
    sla = _resolver_sla(usuario, tipo_ticket)
    if sla:
        ticket.IdSlaConfig = sla.IdSlaConfig
        ticket.TipoSla = sla.TipoSla
        ticket.TiempoRespuestaMinutos = sla.TiempoRespuestaMinutos


def _crear_historial_estado(
    ticket,
    estado_anterior,
    estado_nuevo,
    fecha_cambio=None,
    observacion=None
):
    return TicketHistorialEstado(
        IdTicket=ticket.IdTicket,
        EstadoAnterior=estado_anterior,
        EstadoNuevo=estado_nuevo,
        FechaCambio=fecha_cambio or datetime.now(),
        IdUsuario=(
            current_user.IdUsuario
            if current_user.is_authenticated
            else None
        ),
        Observacion=observacion
    )


def _mensaje_sla_ticket(ticket):
    tipo_sla = ticket.TipoSla
    minutos = ticket.TiempoRespuestaMinutos
    if tipo_sla and minutos is not None:
        etiqueta = dict(TIPOS_SLA).get(tipo_sla, tipo_sla)
        duracion = f"{minutos // 60} h"
        if minutos % 60:
            duracion += f" {minutos % 60} min"
        return f"{etiqueta} · {duracion}"
    return "Sin SLA"


def _obtener_ticket_editable(ticket_id, desde_tablero=False):
    ticket = db.session.get(Ticket, ticket_id)
    if ticket is None:
        abort(404)
    if desde_tablero and current_user.EsAdministrador:
        return ticket
    if current_user.EsAdministrador or ticket.UsuarioCreacion != current_user.IdUsuario:
        abort(403)
    if ticket.Estado not in ESTADOS_EDITABLES and not desde_tablero:
        abort(403)

    return ticket


def _parsear_fecha_ticket(valor):
    for formato in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(valor, formato)
        except ValueError:
            continue
    return None


def _parsear_total_hh_ticket(valor):
    normalizado = valor.replace(" ", "")
    if "," in normalizado and "." in normalizado:
        if normalizado.rfind(",") > normalizado.rfind("."):
            normalizado = normalizado.replace(".", "").replace(",", ".")
        else:
            normalizado = normalizado.replace(",", "")
    else:
        normalizado = normalizado.replace(",", ".")
    return Decimal(normalizado)


def _validar_total_hh_ticket(valor):
    valor = "" if valor is None else str(valor).strip()
    if not valor:
        return [], None

    try:
        total_hh = _parsear_total_hh_ticket(valor)
    except InvalidOperation:
        return ["Total HH debe ser un número válido."], None

    if not total_hh.is_finite() or total_hh < 0:
        return ["Total HH debe ser un número mayor o igual a cero."], None
    if total_hh > Decimal("99999999.99"):
        return ["Total HH supera el valor máximo permitido."], None
    if total_hh % Decimal("0.5") != 0:
        return ["Total HH debe avanzar en incrementos de 0.5."], None
    return [], total_hh


def _validar_cierre_ticket(estado_anterior, estado_nuevo, total_hh, resolucion):
    if estado_nuevo != "Cerrado" or estado_anterior == "Cerrado":
        return []

    errores = []
    if total_hh is None:
        errores.append("Total HH es obligatorio para cerrar el ticket.")
    if not isinstance(resolucion, str) or not resolucion.strip():
        errores.append("La resolución es obligatoria para cerrar el ticket.")
    return errores


def _obtener_tipos_ticket():
    return TipoTicket.query.order_by(TipoTicket.NombreTipo).all()


def _mapear_tipos_ticket(tipos_ticket):
    return {
        tipo.NombreTipo.casefold(): tipo
        for tipo in tipos_ticket
    }


def _validar_valores_ticket(valores, tipos_por_nombre):
    errores = []
    fechas = {}

    for campo, etiqueta in (
        ("fecha_apertura", "Fecha de apertura"),
        ("fecha_cierre", "Fecha de cierre")
    ):
        if not valores[campo]:
            if campo == "fecha_cierre" and valores["estado"] != "Cerrado":
                continue
            errores.append(f"{etiqueta} es obligatoria.")
            continue

        fecha = _parsear_fecha_ticket(valores[campo])
        if fecha is None:
            errores.append(f"{etiqueta} no es válida.")
        else:
            fechas[campo] = fecha

    if (
        "fecha_apertura" in fechas
        and "fecha_cierre" in fechas
        and fechas["fecha_apertura"] > fechas["fecha_cierre"]
    ):
        errores.append(
            "La fecha de apertura debe ser menor o igual a la fecha de cierre."
        )
   

    if (
        "fecha_apertura" in fechas
        and fechas["fecha_apertura"].date() > datetime.now().date()
    ):
        errores.append(
            "La fecha de apertura no puede ser posterior a la fecha actual."
        )


    if (
        "fecha_cierre" in fechas
        and fechas["fecha_cierre"].date() > datetime.now().date()
    ):
        errores.append(
            "La fecha de cierre no puede ser posterior a la fecha actual."
        )



    if not valores["titulo"]:
        errores.append("El título es obligatorio.")
    elif len(valores["titulo"]) > 300:
        errores.append("El título no puede superar los 300 caracteres.")

    if not valores["descripcion"]:
        errores.append("La descripción es obligatoria.")

    if valores["estado"] not in ESTADOS_VALIDOS:
        errores.append("Selecciona un estado válido.")

    tipo_ticket = tipos_por_nombre.get(valores["tipo_ticket"].casefold())
    if tipo_ticket is None:
        errores.append("Selecciona un tipo válido.")

    errores_total_hh, total_hh = _validar_total_hh_ticket(
        valores["total_hh"]
    )
    errores.extend(errores_total_hh)

    return errores, fechas, total_hh, tipo_ticket


@ticket_bp.route(
    "/ticket/nuevo"
)
@login_required
def nuevo_ticket():
    if current_user.EsCliente:
        abort(403)

    hoy = datetime.now()

    contexto_listado = _contexto_listado_embebido(
        "tickets.nuevo_ticket"
    )
    return render_template(
        "tickets/nuevo_ticket.html",
        **contexto_listado,
        fecha=hoy,
        fecha_actual=hoy.strftime("%Y-%m-%d"),
        valores={"estado": "Abierto"},
        errores=[],
        modo_edicion=False,
        tipos_ticket=_obtener_tipos_ticket(),
    )


@ticket_bp.route("/tickets/carga-masiva")
@login_required
def carga_masiva():
    if current_user.EsAdministrador or current_user.EsCliente:
        abort(403)
    return render_template(
        "tickets/carga_masiva.html",
        tipos_ticket=_obtener_tipos_ticket(),
    )


@ticket_bp.route("/ticket/sla-resuelto")
@login_required
def sla_resuelto():
    tipo_nombre = request.args.get("tipo_ticket", "").strip()
    tipo = TipoTicket.query.filter(
        func.lower(TipoTicket.NombreTipo) == tipo_nombre.casefold()
    ).first() if tipo_nombre else None
    if tipo is None:
        return jsonify({"configurado": False, "mensaje": "Selecciona un tipo de ticket."})
    sla = _resolver_sla(current_user._get_current_object(), tipo)
    if sla is None:
        return jsonify({"configurado": False, "mensaje": "Sin SLA configurado."})
    return jsonify({
        "configurado": True,
        "tipo": dict(TIPOS_SLA).get(sla.TipoSla, sla.TipoSla),
        "minutos": sla.TiempoRespuestaMinutos,
        "mensaje": f"{dict(TIPOS_SLA).get(sla.TipoSla, sla.TipoSla)} · {sla.TiempoRespuestaMinutos // 60} h" + (f" {sla.TiempoRespuestaMinutos % 60} min" if sla.TiempoRespuestaMinutos % 60 else "")
    })


@ticket_bp.route("/tickets/guardar-masivo", methods=["POST"])
@login_required
def guardar_tickets_masivos():
    if current_user.EsAdministrador or current_user.EsCliente:
        abort(403)

    datos = request.get_json(silent=True)
    if not isinstance(datos, dict) or not isinstance(datos.get("tickets"), list):
        return jsonify({
            "success": False,
            "mensaje": "La solicitud no contiene una lista de tickets válida.",
            "tickets_guardados": 0,
            "errores": []
        }), 400

    errores = []
    avisos = []
    tickets_validos = []
    fechas_creacion = []
    tipos_por_nombre = _mapear_tipos_ticket(_obtener_tipos_ticket())
    for numero_fila, fila in enumerate(datos["tickets"], start=1):
        if not isinstance(fila, dict):
            errores.append(f"Fila {numero_fila}: datos de fila inválidos.")
            continue

        valores = {}
        for campo in CAMPOS_TICKET:
            valor = fila.get(campo)
            valores[campo] = "" if valor is None else str(valor).strip()
        if not any(valores.values()) or (
            valores["estado"] in ("", "Abierto")
            and not any(
                valores[campo]
                for campo in CAMPOS_TICKET
                if campo != "estado"
            )
        ):
            continue

        if not valores["estado"]:
            valores["estado"] = "Abierto"
        estado_normalizado = valores["estado"].casefold()
        valores["estado"] = next(
            (
                estado
                for estado in ESTADOS_VALIDOS
                if estado.casefold() == estado_normalizado
            ),
            valores["estado"]
        )
        errores_fila, fechas, total_hh, tipo_ticket = _validar_valores_ticket(
            valores,
            tipos_por_nombre
        )
        if errores_fila:
            errores.append(
                f"Fila {numero_fila}: {'; '.join(errores_fila)}"
            )
            continue

        fecha_creacion = datetime.now()
        ticket = Ticket(
            FechaApertura=fechas["fecha_apertura"],
            FechaCierre=fechas.get("fecha_cierre"),
            Titulo=valores["titulo"],
            Descripcion=valores["descripcion"],
            TotalHH=total_hh,
            Estado=valores["estado"],
            FechaEnProgreso=(
                fecha_creacion
                if valores["estado"] == "En Progreso"
                else None
            ),
            AvisoSlaEnviado=False,
            tipo_ticket=tipo_ticket,
            UsuarioCreacion=current_user.IdUsuario
        )
        if _resolver_sla(current_user._get_current_object(), tipo_ticket) is None:
            avisos.append(
                f"Fila {numero_fila}: no hay SLA activo configurado para "
                f"{tipo_ticket.NombreTipo}; el ticket se guardará Sin SLA."
            )
        _asociar_sla_al_ticket(ticket, current_user._get_current_object(), tipo_ticket)
        tickets_validos.append(ticket)
        fechas_creacion.append(fecha_creacion)

    if not tickets_validos and not errores:
        errores.append("Ingresa al menos un ticket antes de guardar.")

    if errores:
        return jsonify({
            "success": False,
            "mensaje": (
                "No se guardó ningún ticket. "
                f"Se encontraron {len(errores)} problema(s)."
            ),
            "tickets_guardados": 0,
            "errores": errores,
            "avisos": avisos
        }), 400

    try:
        db.session.add_all(tickets_validos)
        db.session.flush()
        db.session.add_all(
            _crear_historial_estado(
                ticket,
                None,
                ticket.Estado,
                fecha_cambio=fecha_creacion,
                observacion="Creación de ticket"
            )
            for ticket, fecha_creacion in zip(tickets_validos, fechas_creacion)
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("No se pudo guardar el lote de tickets.")
        return jsonify({
            "success": False,
            "mensaje": "Ocurrió un error al guardar. No se guardó ningún ticket.",
            "tickets_guardados": 0,
            "errores": [],
            "avisos": []
        }), 500

    cantidad = len(tickets_validos)
    sustantivo = "ticket" if cantidad == 1 else "tickets"
    mensaje_exito = f"Se guardaron {cantidad} {sustantivo} correctamente."
    mensaje_flash = mensaje_exito
    if avisos:
        mensaje_flash += " " + " ".join(avisos)
    flash(mensaje_flash, "carga-masiva")
    return jsonify({
        "success": True,
        "mensaje": mensaje_exito,
        "tickets_guardados": cantidad,
        "errores": [],
        "avisos": avisos
    })


@ticket_bp.route(
    "/ticket/<int:ticket_id>/editar"
)
@login_required
def editar_ticket(ticket_id):
    if current_user.EsCliente:
        abort(403)
    desde_tablero = request.args.get("origen") == "tablero"
    ticket = _obtener_ticket_editable(ticket_id, desde_tablero=desde_tablero)
    valores = {
        "fecha_apertura": ticket.FechaApertura.strftime("%Y-%m-%d"),
        "fecha_cierre": (
            ticket.FechaCierre.strftime("%Y-%m-%d")
            if ticket.FechaCierre
            else ""
        ),
        "titulo": ticket.Titulo,
        "descripcion": ticket.Descripcion,
        "total_hh": (
            str(ticket.TotalHH) if ticket.TotalHH is not None else ""
        ),
        "estado": ticket.Estado,
        "tipo_ticket": (
            ticket.tipo_ticket.NombreTipo
            if ticket.tipo_ticket
            else ""
        ),
        "tipo_sla": ticket.sla_config.TipoSla if ticket.sla_config else ""
    }

    contexto_listado = _contexto_listado_embebido(
        "tickets.editar_ticket",
        {"ticket_id": ticket_id}
    )
    return render_template(
        "tickets/nuevo_ticket.html",
        **contexto_listado,
        fecha=ticket.FechaApertura,
        fecha_actual=datetime.now().strftime("%Y-%m-%d"),
        valores=valores,
        errores=[],
        modo_edicion=True,
        ticket=ticket,
        tipos_ticket=_obtener_tipos_ticket(),
        origen_edicion="tablero" if desde_tablero else "lista",
        sla_mensaje=_mensaje_sla_ticket(ticket),
        tipo_ticket_original=valores["tipo_ticket"],
    )


@ticket_bp.route(
    "/tickets"
)
@login_required
def listar_tickets():
    (
        consulta,
        errores,
        valores_filtro,
        empresas,
        usuarios
    ) = _consulta_tickets_filtrada()
    paginacion = None

    if not errores:
        pagina = request.args.get("page", 1, type=int) or 1
        pagina = max(pagina, 1)
        # Incluye la configuración y los umbrales SLA de los tickets listados.
        consulta = consulta.options(joinedload(Ticket.sla_config))
        consulta, orden_actual, direccion_actual = _aplicar_orden_tickets(
            consulta,
            request.args.get("sort", "").strip(),
            request.args.get("direction", "").strip()
        )
        paginacion = consulta.paginate(
            page=pagina,
            per_page=TICKETS_POR_PAGINA,
            error_out=False
        )
        if pagina > (paginacion.pages or 1):
            paginacion = consulta.paginate(
                page=paginacion.pages or 1,
                per_page=TICKETS_POR_PAGINA,
                error_out=False
            )
    else:
        orden_actual = "id"
        direccion_actual = "desc"

    filtros_enlace = {
        campo: valor
        for campo, valor in valores_filtro.items()
        if valor
    }
    filtros_enlace["sort"] = orden_actual
    filtros_enlace["direction"] = direccion_actual
    filtros_sin_orden = {
        campo: valor
        for campo, valor in filtros_enlace.items()
        if campo not in ("sort", "direction")
    }
    filtros_gestion = {
        campo: valor
        for campo, valor in filtros_enlace.items()
        if campo != "estado"
    }
    exportar_csv_url = url_for(
        "tickets.exportar_tickets",
        formato="csv",
        **filtros_enlace
    )
    exportar_excel_url = url_for(
        "tickets.exportar_tickets",
        formato="xlsx",
        **filtros_enlace
    )
    ahora_sla = datetime.now()
    datos_sla_por_ticket = {}
    for ticket in paginacion.items if paginacion else []:
        sla = ticket.sla_config
        datos_sla_por_ticket[ticket.IdTicket] = {
            "segundos_restantes": (
                _segundos_restantes_sla(ticket, ahora_sla)
                if ticket.Estado == "En Progreso" else None
            ),
            "sla_en_horario": (
                esta_en_horario_sla(ahora_sla, sla)
                if sla is not None else False
            )
        }

    return render_template(
        "tickets/listar_tickets.html",
        tickets=paginacion.items if paginacion else [],
        paginacion=paginacion,
        errores=errores,
        valores_filtro=valores_filtro,
        filtros_enlace=filtros_enlace,
        filtros_sin_orden=filtros_sin_orden,
        filtros_gestion=filtros_gestion,
        orden_actual=orden_actual,
        direccion_actual=direccion_actual,
        exportar_csv_url=exportar_csv_url,
        exportar_excel_url=exportar_excel_url,
        empresas=empresas,
        usuarios=usuarios,
        estados=ESTADOS_VALIDOS,
        tipos_ticket=_obtener_tipos_ticket(),
        # Proporciona una referencia del servidor para compensar el reloj del navegador.
        server_now_epoch_ms=int(ahora_sla.timestamp() * 1000),
        server_now_local=ahora_sla.isoformat(timespec="milliseconds"),
        datos_sla_por_ticket=datos_sla_por_ticket
    ), 400 if errores else 200



@ticket_bp.route("/tickets/gestion")
@login_required
def gestion_tickets():
    if current_user.EsCliente:
        abort(403)

    (
        consulta,
        errores,
        valores_filtro,
        empresas,
        usuarios
    ) = _consulta_tickets_filtrada(incluir_estado=False)
    # Carga la configuración SLA para evitar consultas adicionales por ticket.
    if not errores:
        consulta = consulta.options(joinedload(Ticket.sla_config))
        tickets = consulta.order_by(Ticket.IdTicket.desc()).all()
    else:
        tickets = []

    # Replica el cálculo utilizado en Listar Tickets para mantener
    # el mismo contador, horario y semáforo SLA en la vista Kanban.
    ahora_sla = datetime.now()
    datos_sla_por_ticket = {}
    for ticket in tickets:
        sla = ticket.sla_config
        datos_sla_por_ticket[ticket.IdTicket] = {
            "segundos_restantes": (
                _segundos_restantes_sla(ticket, ahora_sla)
                if ticket.Estado == "En Progreso" else None
            ),
            "sla_en_horario": (
                esta_en_horario_sla(ahora_sla, sla)
                if sla is not None else False
            )
        }

    return render_template(
        "tickets/gestion_tickets.html",
        tickets=tickets,
        errores=errores,
        valores_filtro=valores_filtro,
        empresas=empresas,
        usuarios=usuarios,
        tipos_ticket=_obtener_tipos_ticket(),
        etiquetas_sla=dict(TIPOS_SLA),
        server_now_epoch_ms=int(ahora_sla.timestamp() * 1000),
        server_now_local=ahora_sla.isoformat(timespec="milliseconds"),
        datos_sla_por_ticket=datos_sla_por_ticket
    ), 400 if errores else 200


@ticket_bp.route("/ticket/<int:ticket_id>/estado", methods=["POST"])
@login_required
def actualizar_estado_ticket(ticket_id):
    if current_user.EsCliente:
        abort(403)
    datos = request.get_json(silent=True)
    estado = datos.get("estado") if isinstance(datos, dict) else None
    if estado not in ESTADOS_VALIDOS:
        return jsonify({
            "success": False,
            "mensaje": "Selecciona un estado válido."
        }), 400

    ticket = db.session.get(Ticket, ticket_id)
    if ticket is None:
        return jsonify({
            "success": False,
            "mensaje": "El ticket no existe."
        }), 404
    if not current_user.EsAdministrador and (
        ticket.UsuarioCreacion != current_user.IdUsuario
    ):
        abort(403)

    estado_anterior = ticket.Estado
    estado_cambiado = estado_anterior != estado
    es_reapertura = (
        estado_anterior == "Cerrado"
        and estado in ("Abierto", "En Progreso")
    )
    es_cierre = estado_anterior != "Cerrado" and estado == "Cerrado"
    observacion_cierre = datos.get("observacion_cierre", "")
    if not isinstance(observacion_cierre, str):
        observacion_cierre = ""
    observacion_cierre = observacion_cierre.strip()
    observacion_reapertura = datos.get("observacion_reapertura", "")
    if not isinstance(observacion_reapertura, str):
        observacion_reapertura = ""
    observacion_reapertura = observacion_reapertura.strip()
    if es_reapertura and not observacion_reapertura:
        return jsonify({
            "success": False,
            "mensaje": "La observación es obligatoria para reabrir el ticket."
        }), 400

    total_hh_cierre = ticket.TotalHH
    errores_total_hh = []
    if es_cierre and total_hh_cierre is None:
        errores_total_hh, total_hh_cierre = _validar_total_hh_ticket(
            datos.get("total_hh")
        )
    errores_cierre = _validar_cierre_ticket(
        estado_anterior,
        estado,
        total_hh_cierre,
        observacion_cierre
    )
    errores_cierre = errores_total_hh + [
        error for error in errores_cierre if error not in errores_total_hh
    ]
    if errores_cierre:
        return jsonify({
            "success": False,
            "mensaje": " ".join(errores_cierre)
        }), 400

    fecha_cambio = datetime.now() if estado_cambiado else None
    if es_cierre and ticket.TotalHH is None:
        ticket.TotalHH = total_hh_cierre
    ticket.Estado = estado
    if estado_cambiado and estado == "En Progreso":
        # Reinicia la fecha de inicio del plazo al entrar en "En Progreso".
        ticket.FechaEnProgreso = fecha_cambio
        ticket.AvisoSlaEnviado = False
    ticket.FechaCierre = (
        datetime.now() if estado == "Cerrado" else None
    )
    if estado_cambiado:
        db.session.add(_crear_historial_estado(
            ticket,
            estado_anterior,
            estado,
            fecha_cambio=fecha_cambio,
            observacion=(
                observacion_cierre if es_cierre
                else observacion_reapertura if es_reapertura
                else None
            )
        ))
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "No se pudo actualizar el estado del ticket %s.",
            ticket_id
        )
        return jsonify({
            "success": False,
            "mensaje": "No se pudo guardar el nuevo estado."
        }), 500

    return jsonify({
        "success": True,
        "estado": ticket.Estado,
        "fecha_cierre": (
            ticket.FechaCierre.strftime("%d/%m/%Y")
            if ticket.FechaCierre else None
        ),
        "total_hh": str(ticket.TotalHH) if ticket.TotalHH is not None else None
    })


def _consulta_tickets_filtrada(incluir_estado=True):
    fecha_desde_predeterminada = ""
    if (
        "fecha_desde" not in request.args
        and "fecha_hasta" not in request.args
    ):
        if current_user.EsAdministrador or current_user.EsCliente:
            fecha_desde_predeterminada = (
                datetime.now() - timedelta(days=30)
            ).date().isoformat()
        else:
            fecha_desde_predeterminada = (
                datetime.now() - timedelta(days=7)
            ).date().isoformat()

    valores_filtro = {
        "fecha_desde": request.args.get(
            "fecha_desde",
            fecha_desde_predeterminada
        ).strip(),
        "fecha_hasta": request.args.get("fecha_hasta", "").strip(),
        "tipo_ticket_id": request.args.get("tipo_ticket_id", "").strip()
    }
    if incluir_estado:
        valores_filtro["estado"] = request.args.get("estado", "").strip()
    errores = []
    fecha_desde = None
    fecha_hasta = None
    fechas_filtro = {}

    for campo, etiqueta in (
        ("fecha_desde", "Fecha desde"),
        ("fecha_hasta", "Fecha hasta")
    ):
        if not valores_filtro[campo]:
            continue
        try:
            fechas_filtro[campo] = datetime.strptime(
                valores_filtro[campo],
                "%Y-%m-%d"
            ).date()
        except ValueError:
            errores.append(f"{etiqueta} no es válida.")

    fecha_desde = fechas_filtro.get("fecha_desde")
    fecha_hasta = fechas_filtro.get("fecha_hasta")
    if fecha_desde and fecha_hasta and fecha_desde > fecha_hasta:
        errores.append("La fecha desde debe ser menor o igual a la fecha hasta.")

    if (
        incluir_estado
        and valores_filtro["estado"]
        and valores_filtro["estado"] not in ESTADOS_VALIDOS
    ):
        errores.append("Selecciona un estado válido.")

    tipo_ticket_id = None
    if valores_filtro["tipo_ticket_id"]:
        try:
            tipo_ticket_id = int(valores_filtro["tipo_ticket_id"])
        except ValueError:
            errores.append("Selecciona un tipo válido.")
        else:
            if db.session.get(TipoTicket, tipo_ticket_id) is None:
                errores.append("El tipo seleccionado no existe.")
                tipo_ticket_id = None

    valores_filtro["empresa_id"] = ""
    valores_filtro["usuario_id"] = ""
    empresas = []
    usuarios = []
    if current_user.EsAdministrador:
        valores_filtro["empresa_id"] = request.args.get("empresa_id", "").strip()
        valores_filtro["usuario_id"] = request.args.get("usuario_id", "").strip()
        empresas = Empresa.query.order_by(Empresa.NombreEmpresa).all()
        usuarios = User.query.filter(
            User.MostrarEnListas.is_(True)
        ).order_by(User.Usuario).all()
    elif current_user.EsCliente:
        valores_filtro["usuario_id"] = request.args.get("usuario_id", "").strip()
        if current_user.IdEmpresa:
            usuarios = User.query.filter_by(
                IdEmpresa=current_user.IdEmpresa
            ).filter(
                User.MostrarEnListas.is_(True)
            ).order_by(User.Usuario).all()

    empresa_id = None
    usuario_id = None
    for campo, modelo, etiqueta in (
        ("empresa_id", Empresa, "empresa"),
        ("usuario_id", User, "usuario")
    ):
        valor = valores_filtro[campo]
        if not valor:
            continue
        try:
            identificador = int(valor)
        except ValueError:
            if etiqueta == "empresa":
                errores.append("Selecciona una empresa válida.")
            else:
                errores.append("Selecciona un usuario válido.")
            continue
        registro = db.session.get(modelo, identificador)
        if registro is None:
            if etiqueta == "empresa":
                errores.append("La empresa seleccionada no existe.")
            else:
                errores.append("El usuario seleccionado no existe.")
            continue
        if (
            etiqueta == "usuario"
            and current_user.EsCliente
            and registro.IdEmpresa != current_user.IdEmpresa
        ):
            errores.append("El usuario seleccionado no pertenece a tu empresa.")
            continue
        if campo == "empresa_id":
            empresa_id = identificador
        else:
            usuario_id = identificador

    consulta = Ticket.query
    if not current_user.EsAdministrador and not current_user.EsCliente:
        consulta = consulta.filter(
            Ticket.UsuarioCreacion == current_user.IdUsuario
        )
    elif current_user.EsAdministrador:
        consulta = consulta.outerjoin(
            Ticket.usuario_creacion
        ).outerjoin(
            User.empresa
        ).options(
            contains_eager(
                Ticket.usuario_creacion
            ).contains_eager(User.empresa)
        )
    else:
        consulta = consulta.outerjoin(
            Ticket.usuario_creacion
        ).outerjoin(
            User.empresa
        ).options(
            contains_eager(
                Ticket.usuario_creacion
            ).contains_eager(User.empresa)
        )
        if current_user.IdEmpresa:
            consulta = consulta.filter(User.IdEmpresa == current_user.IdEmpresa)
        else:
            consulta = consulta.filter(Ticket.IdTicket == -1)

    if fecha_desde:
        consulta = consulta.filter(
            Ticket.FechaApertura >= datetime.combine(
                fecha_desde,
                datetime.min.time()
            )
        )
    if fecha_hasta:
        consulta = consulta.filter(
            Ticket.FechaApertura < datetime.combine(
                fecha_hasta + timedelta(days=1),
                datetime.min.time()
            )
        )
    if incluir_estado and valores_filtro["estado"]:
        consulta = consulta.filter(Ticket.Estado == valores_filtro["estado"])
    if tipo_ticket_id is not None:
        consulta = consulta.filter(Ticket.IdTipoTicket == tipo_ticket_id)
    if empresa_id is not None and current_user.EsAdministrador:
        consulta = consulta.filter(User.IdEmpresa == empresa_id)
    if usuario_id is not None and (
        current_user.EsAdministrador or current_user.EsCliente
    ):
        consulta = consulta.filter(Ticket.UsuarioCreacion == usuario_id)

    return consulta, errores, valores_filtro, empresas, usuarios


def _contexto_listado_embebido(endpoint, view_args=None):
    """
    Prepara el listado que acompaña al formulario de nuevo/editar ticket.
    Reutiliza la misma consulta, filtros, permisos, orden y cálculo SLA
    que la vista independiente de Listar Tickets.
    """
    consulta, errores_lista, valores_filtro, empresas, usuarios = (
        _consulta_tickets_filtrada()
    )
    paginacion = None
    if not errores_lista:
        pagina = max(request.args.get("page", 1, type=int) or 1, 1)
        consulta = consulta.options(joinedload(Ticket.sla_config))
        consulta, orden_actual, direccion_actual = _aplicar_orden_tickets(
            consulta,
            request.args.get("sort", "").strip(),
            request.args.get("direction", "").strip()
        )
        paginacion = consulta.paginate(
            page=pagina,
            per_page=TICKETS_POR_PAGINA,
            error_out=False
        )
        if pagina > (paginacion.pages or 1):
            paginacion = consulta.paginate(
                page=paginacion.pages or 1,
                per_page=TICKETS_POR_PAGINA,
                error_out=False
            )
    else:
        orden_actual = "id"
        direccion_actual = "desc"

    filtros_enlace = {
        campo: valor for campo, valor in valores_filtro.items() if valor
    }
    filtros_enlace["sort"] = orden_actual
    filtros_enlace["direction"] = direccion_actual
    filtros_sin_orden = {
        campo: valor for campo, valor in filtros_enlace.items()
        if campo not in ("sort", "direction")
    }
    filtros_gestion = {
        campo: valor for campo, valor in filtros_enlace.items()
        if campo != "estado"
    }
    exportar_csv_url = url_for(
        "tickets.exportar_tickets", formato="csv", **filtros_enlace
    )
    exportar_excel_url = url_for(
        "tickets.exportar_tickets", formato="xlsx", **filtros_enlace
    )

    ahora_sla = datetime.now()
    datos_sla_por_ticket = {}
    tickets_lista = paginacion.items if paginacion else []
    for ticket_lista in tickets_lista:
        sla = ticket_lista.sla_config
        datos_sla_por_ticket[ticket_lista.IdTicket] = {
            "segundos_restantes": (
                _segundos_restantes_sla(ticket_lista, ahora_sla)
                if ticket_lista.Estado == "En Progreso" else None
            ),
            "sla_en_horario": (
                esta_en_horario_sla(ahora_sla, sla)
                if sla is not None else False
            )
        }

    return {
        "tickets": tickets_lista,
        "paginacion": paginacion,
        "errores_listado": errores_lista,
        "valores_filtro": valores_filtro,
        "filtros_enlace": filtros_enlace,
        "filtros_sin_orden": filtros_sin_orden,
        "filtros_gestion": filtros_gestion,
        "orden_actual": orden_actual,
        "direccion_actual": direccion_actual,
        "exportar_csv_url": exportar_csv_url,
        "exportar_excel_url": exportar_excel_url,
        "empresas": empresas,
        "usuarios": usuarios,
        "estados": ESTADOS_VALIDOS,
        "server_now_epoch_ms": int(ahora_sla.timestamp() * 1000),
        "server_now_local": ahora_sla.isoformat(timespec="milliseconds"),
        "datos_sla_por_ticket": datos_sla_por_ticket,
        "listado_endpoint": endpoint,
        "listado_view_args": view_args or {}
    }


def _valor_exportacion_segura(valor):
    if isinstance(valor, str) and valor.lstrip(" \t\r\n").startswith(
        ("=", "+", "-", "@")
    ):
        return "'" + valor
    return valor


def _fila_exportacion(ticket):
    usuario = ticket.usuario_creacion
    empresa = usuario.empresa if usuario else None
    grupo = usuario.grupo if usuario else None
    return [
        ticket.IdTicket,
        usuario.Usuario if usuario else "Sin usuario",
        empresa.NombreEmpresa if empresa else "Sin empresa",
        grupo.NombreGrupo if grupo else "Sin grupo",
        ticket.Titulo or "",
        ticket.Descripcion or "",
        ticket.tipo_ticket.NombreTipo if ticket.tipo_ticket else "",
        ticket.FechaApertura.strftime("%d/%m/%Y") if ticket.FechaApertura else "",
        ticket.FechaCierre.strftime("%d/%m/%Y") if ticket.FechaCierre else "",
        ticket.Estado or "",
        float(ticket.TotalHH) if ticket.TotalHH is not None else None
    ]


@ticket_bp.route("/tickets/exportar/<formato>")
@login_required
def exportar_tickets(formato):
    if not current_user.EsAdministrador and not current_user.EsCliente:
        abort(403)
    if formato not in {"csv", "xlsx"}:
        abort(404)

    consulta, errores, _, _, _ = _consulta_tickets_filtrada()
    if errores:
        return redirect(url_for(
            "tickets.listar_tickets",
            **request.args.to_dict()
        ))

    consulta, _, _ = _aplicar_orden_tickets(
        consulta,
        request.args.get("sort", "").strip(),
        request.args.get("direction", "").strip()
    )
    tickets = consulta.all()
    encabezados = [
        "N.º",
        "Usuario",
        "Empresa",
        "Grupo",
        "Título",
        "Descripción",
        "Tipo",
        "Fecha apertura",
        "Fecha cierre",
        "Estado",
        "Total HH"
    ]
    filas = [_fila_exportacion(ticket) for ticket in tickets]

    if formato == "csv":
        salida = io.StringIO(newline="")
        escritor = csv.writer(salida)
        escritor.writerow(encabezados)
        for fila in filas:
            escritor.writerow(
                _valor_exportacion_segura(valor)
                for valor in fila
            )
        return Response(
            "\ufeff" + salida.getvalue(),
            mimetype="text/csv",
            headers={
                "Content-Disposition": 'attachment; filename="tickets.csv"'
            }
        )

    libro = Workbook()
    hoja = libro.active
    hoja.title = "Tickets"
    hoja.append(encabezados)
    for celda in hoja[1]:
        celda.font = Font(bold=True)
    for fila in filas:
        hoja.append([
            _valor_exportacion_segura(valor)
            for valor in fila
        ])
        for celda in hoja[hoja.max_row]:
            if isinstance(celda.value, str):
                celda.data_type = "s"
    hoja.freeze_panes = "A2"
    hoja.auto_filter.ref = hoja.dimensions

    salida = BytesIO()
    libro.save(salida)
    salida.seek(0)
    return send_file(
        salida,
        as_attachment=True,
        download_name="tickets.xlsx",
        mimetype=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        )
    )


@ticket_bp.route(
    "/ticket/guardar",
    methods=["POST"],
    defaults={"ticket_id": None}
)
@ticket_bp.route(
    "/ticket/guardar/<int:ticket_id>",
    methods=["POST"]
)
@login_required
def guardar_ticket(ticket_id=None):
    if current_user.EsCliente:
        abort(403)
    origen_edicion = (
        "tablero"
        if request.form.get("origen_edicion") == "tablero"
        else "lista"
    )

    ticket = (
        _obtener_ticket_editable(
            ticket_id,
            desde_tablero=origen_edicion == "tablero"
        )
        if ticket_id is not None
        else Ticket()
    )
    tipo_ticket_original_id = ticket.IdTipoTicket if ticket_id is not None else None

    valores = {
        campo: request.form.get(campo, "").strip()
        for campo in CAMPOS_TICKET
    }
    if ticket_id is None and not valores["estado"]:
        valores["estado"] = "Abierto"
    if ticket_id is not None:
        valores["fecha_apertura"] = ticket.FechaApertura.strftime("%Y-%m-%d")

    estado_anterior = ticket.Estado if ticket_id is not None else None
    estado_cambiado = (
        ticket_id is not None
        and estado_anterior != valores["estado"]
    )
    es_reapertura = (
        estado_anterior == "Cerrado"
        and valores["estado"] in ("Abierto", "En Progreso")
    )
    es_cierre = (
        valores["estado"] == "Cerrado"
        and estado_anterior != "Cerrado"
    )
    observacion_reapertura = request.form.get(
        "observacion_reapertura",
        ""
    ).strip()
    observacion_cierre = request.form.get(
        "observacion_cierre",
        ""
    ).strip()

    tipos_ticket = _obtener_tipos_ticket()
    errores, fechas, total_hh, tipo_ticket = _validar_valores_ticket(
        valores,
        _mapear_tipos_ticket(tipos_ticket)
    )
    total_hh_cierre = (
        total_hh if total_hh is not None else ticket.TotalHH
    )
    errores.extend(_validar_cierre_ticket(
        estado_anterior,
        valores["estado"],
        total_hh_cierre,
        observacion_cierre
    ))
    if es_reapertura and not observacion_reapertura:
        errores.append("La observación es obligatoria para reabrir el ticket.")

    if errores:
        contexto_listado = _contexto_listado_embebido(
            "tickets.editar_ticket" if ticket_id is not None else "tickets.nuevo_ticket",
            {"ticket_id": ticket_id} if ticket_id is not None else {}
        )
        return render_template(
            "tickets/nuevo_ticket.html",
            **contexto_listado,
            fecha=datetime.now(),
            fecha_actual=datetime.now().strftime("%Y-%m-%d"),
            valores=valores,
            errores=errores,
            modo_edicion=ticket_id is not None,
            ticket=ticket,
            tipos_ticket=tipos_ticket,
            origen_edicion=origen_edicion,
            sla_mensaje=_mensaje_sla_ticket(ticket),
            tipo_ticket_original=(
                ticket.tipo_ticket.NombreTipo if ticket.tipo_ticket else ""
            ),
            observacion_reapertura=observacion_reapertura,
            observacion_cierre=observacion_cierre
        ), 400

    fecha_cambio = (
        datetime.now()
        if ticket_id is None or estado_cambiado
        else None
    )

    if ticket_id is None:
        ticket.FechaApertura = fechas["fecha_apertura"]
        ticket.FechaEnProgreso = (
            fecha_cambio if valores["estado"] == "En Progreso" else None
        )
        ticket.AvisoSlaEnviado = False
    elif estado_cambiado and valores["estado"] == "En Progreso":
        # Reinicia la fecha de inicio del plazo al entrar en "En Progreso".
        ticket.FechaEnProgreso = fecha_cambio
        ticket.AvisoSlaEnviado = False

    ticket.FechaCierre = (
        None if es_reapertura else fechas.get("fecha_cierre")
    )
    ticket.Titulo = valores["titulo"]
    ticket.Descripcion = valores["descripcion"]
    if total_hh is not None or ticket_id is None:
        ticket.TotalHH = total_hh
    ticket.Estado = valores["estado"]
    ticket.tipo_ticket = tipo_ticket

    if ticket_id is None:
        ticket.UsuarioCreacion = current_user.IdUsuario
        user = db.session.get(User, current_user.IdUsuario)
        _asociar_sla_al_ticket(ticket, user, tipo_ticket)
    elif tipo_ticket_original_id != tipo_ticket.IdTipoTicket:
        ticket.IdSlaConfig = None
        ticket.TipoSla = None
        ticket.TiempoRespuestaMinutos = None
        user = db.session.get(User, ticket.UsuarioCreacion)
        _asociar_sla_al_ticket(ticket, user, tipo_ticket)

    db.session.add(ticket)
    db.session.flush()
    if ticket_id is None:
        db.session.add(_crear_historial_estado(
            ticket,
            None,
            ticket.Estado,
            fecha_cambio=fecha_cambio,
            observacion=(
                observacion_cierre if es_cierre else "Creación de ticket"
            )
        ))
    elif estado_cambiado:
        db.session.add(_crear_historial_estado(
            ticket,
            estado_anterior,
            ticket.Estado,
            fecha_cambio=fecha_cambio,
            observacion=(
                observacion_cierre if es_cierre
                else observacion_reapertura if es_reapertura
                else None
            )
        ))

    db.session.commit()

    if ticket_id is None:
        flash("Ticket registrado correctamente")
        return redirect(url_for("tickets.listar_tickets"))

    flash("Ticket actualizado correctamente")
    return redirect(url_for(
        "tickets.gestion_tickets"
        if origen_edicion == "tablero"
        else "tickets.listar_tickets"
    ))



@ticket_bp.route("/<int:ticket_id>/historial", methods=["GET"])
@login_required
def historial_ticket(ticket_id):

    ticket = Ticket.query.get_or_404(ticket_id)

    # Validar permisos de acceso al ticket
    if not current_user.EsAdministrador:

        if current_user.EsCliente:
            usuario_creacion = ticket.usuario_creacion

            if (
                usuario_creacion is None
                or usuario_creacion.IdEmpresa != current_user.IdEmpresa
            ):
                abort(403)

        elif ticket.UsuarioCreacion != current_user.IdUsuario:
            abort(403)

    movimientos = (
        TicketHistorialEstado.query
        .filter_by(IdTicket=ticket_id)
        .order_by(TicketHistorialEstado.FechaCambio.desc())
        .all()
    )

    historial = []

    for movimiento in movimientos:
        historial.append({
            "estado_anterior": movimiento.EstadoAnterior or "—",
            "estado_nuevo": movimiento.EstadoNuevo or "—",
            "fecha_cambio": (
                movimiento.FechaCambio.strftime("%d-%m-%Y %H:%M")
                if movimiento.FechaCambio else ""
            ),
            "usuario": (
                movimiento.usuario.Usuario
                if movimiento.usuario else "Sistema"
            ),
            "observacion": movimiento.Observacion or ""
        })

    return jsonify({"historial": historial})