from models import db

class Ticket(db.Model):

    __tablename__ = "Tickets"

    IdTicket = db.Column(
        db.Integer,
        primary_key=True
    )

    FechaApertura = db.Column(
        db.DateTime
    )

    FechaCierre = db.Column(
        db.DateTime
    )

    Titulo = db.Column(
        db.String(300)
    )

    Descripcion = db.Column(
        db.Text
    )

    TotalHH = db.Column(
        db.Numeric(10,2)
    )

    Estado = db.Column(
        db.String(30)
    )

    IdTipoTicket = db.Column(
        db.Integer,
        db.ForeignKey("TiposTicket.IdTipoTicket"),
        nullable=False
    )

    IdSlaConfig = db.Column(
        db.Integer,
        db.ForeignKey("SlaConfig.IdSlaConfig"),
        nullable=True
    )

    TipoSla = db.Column(db.String(10), nullable=True)

    TiempoRespuestaMinutos = db.Column(db.Integer, nullable=True)

    FechaEnProgreso = db.Column(
        db.DateTime,
        nullable=True,
        default=None
    )

    AvisoSlaEnviado = db.Column(
        db.Boolean,
        nullable=False,
        default=False
    )

    UsuarioCreacion = db.Column(
        db.Integer,
        db.ForeignKey(
            "Usuarios.IdUsuario"
        )
    )

    usuario_creacion = db.relationship(
        "User",
        foreign_keys=[UsuarioCreacion]
    )

    tipo_ticket = db.relationship(
        "TipoTicket",
        foreign_keys=[IdTipoTicket]
    )

    sla_config = db.relationship("SlaConfig", foreign_keys=[IdSlaConfig])