from models import db


class Empresa(db.Model):
    __tablename__ = "Empresas"

    IdEmpresa = db.Column(db.Integer, primary_key=True)
    NombreEmpresa = db.Column(db.String(200), unique=True, nullable=False)
    NombreServicio = db.Column(
        db.String(200),
        nullable=False,
        default=""
    )
    FechaInicio = db.Column(db.Date, nullable=True)
    LogoEmpresa = db.Column(db.LargeBinary, nullable=True)
    LogoMimeType = db.Column(db.String(50), nullable=True)

    grupos = db.relationship(
        "GrupoTrabajo",
        secondary="EmpresasGrupos",
        back_populates="empresas",
        order_by="GrupoTrabajo.NombreGrupo"
    )