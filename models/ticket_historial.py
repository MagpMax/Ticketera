from datetime import datetime

from models import db


class TicketHistorialEstado(db.Model):
    __tablename__ = "TicketHistorialEstado"

    IdHistorial = db.Column(
        db.Integer,
        primary_key=True,
        autoincrement=True,
        nullable=False
    )

    IdTicket = db.Column(
        db.Integer,
        db.ForeignKey("Tickets.IdTicket", ondelete="CASCADE"),
        nullable=False,
        index=True
    )

    EstadoAnterior = db.Column(
        db.String(50),
        nullable=True,
        default=None
    )
    

    EstadoNuevo = db.Column(
        db.String(50),
        nullable=False
    )

    FechaCambio = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.now
    )

    IdUsuario = db.Column(
        db.Integer,
        db.ForeignKey("Usuarios.IdUsuario"),
        nullable=True
    )

    Observacion = db.Column(
        db.Text,
        nullable=True,
        default=None
    )

    ticket = db.relationship(
    "Ticket",
    backref=db.backref(
        "historial_estados",
        lazy="select"
    )
    )

    usuario = db.relationship(
        "User",
        foreign_keys=[IdUsuario]
    )
