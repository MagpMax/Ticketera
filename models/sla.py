from sqlalchemy import CheckConstraint, UniqueConstraint

from models import db


TIPOS_SLA = (
    ("ALTO", "Alto"),
    ("MEDIO", "Medio"),
    ("BAJO", "Bajo"),
)
TIPOS_SLA_VALIDOS = tuple(codigo for codigo, _ in TIPOS_SLA)
DIAS_SEMANA = (
    (0, "Lun"),
    (1, "Mar"),
    (2, "Mié"),
    (3, "Jue"),
    (4, "Vie"),
    (5, "Sáb"),
    (6, "Dom"),
)


class SlaConfig(db.Model):
    __tablename__ = "SlaConfig"
    __table_args__ = (
        UniqueConstraint(
            "IdEmpresa", "IdGrupo", "IdTipoTicket",
            name="uq_sla_empresa_grupo_tipo"
        ),
        CheckConstraint(
            "TipoSla IN ('ALTO', 'MEDIO', 'BAJO')",
            name="ck_sla_tipo_valido"
        ),
        CheckConstraint(
            '"TiempoRespuestaMinutos" > 0',
            name="ck_sla_tiempo_positivo"
        ),
    )

    IdSlaConfig = db.Column(db.Integer, primary_key=True)
    IdEmpresa = db.Column(
        db.Integer, db.ForeignKey("Empresas.IdEmpresa"), nullable=False
    )
    IdGrupo = db.Column(
        db.Integer, db.ForeignKey("GruposTrabajo.IdGrupo"), nullable=False
    )
    IdTipoTicket = db.Column(
        db.Integer, db.ForeignKey("TiposTicket.IdTipoTicket"), nullable=False
    )
    TipoSla = db.Column(db.String(10), nullable=False)
    TiempoRespuestaMinutos = db.Column(db.Integer, nullable=False)
    PorcentajeVerde = db.Column(
        db.Integer, nullable=False, default=70, server_default="70"
    )
    PorcentajeAmarillo = db.Column(
        db.Integer, nullable=False, default=30, server_default="30"
    )
    Es24x7 = db.Column(
        db.Boolean, nullable=False, default=False, server_default="0"
    )
    DiasHabilitados = db.Column(
        db.String(50),
        nullable=False,
        default="0,1,2,3,4",
        server_default="0,1,2,3,4"
    )
    HoraInicio = db.Column(
        db.String(5), nullable=False, default="09:00", server_default="09:00"
    )
    HoraFin = db.Column(
        db.String(5), nullable=False, default="18:00", server_default="18:00"
    )
    Activo = db.Column(db.Boolean, nullable=False, default=True, server_default="1")

    empresa = db.relationship("Empresa")
    grupo = db.relationship("GrupoTrabajo")
    tipo_ticket = db.relationship("TipoTicket")
