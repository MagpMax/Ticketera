 CREATE TABLE "Empresas" (
	"IdEmpresa" INTEGER NOT NULL, 
	"NombreEmpresa" VARCHAR(200) NOT NULL, 
	"NombreServicio" VARCHAR(200) NOT NULL DEFAULT '',
	"FechaInicio" DATE,
	"LogoEmpresa" BLOB,
	"LogoMimeType" VARCHAR(50),
	PRIMARY KEY ("IdEmpresa"), 
	UNIQUE ("NombreEmpresa")
);

CREATE TABLE "GruposTrabajo" (
	"IdGrupo" INTEGER NOT NULL,
	"NombreGrupo" VARCHAR(150) NOT NULL,
	PRIMARY KEY ("IdGrupo"),
	UNIQUE ("NombreGrupo")
);

CREATE TABLE "EmpresasGrupos" (
	"IdEmpresa" INTEGER NOT NULL,
	"IdGrupo" INTEGER NOT NULL,
	PRIMARY KEY ("IdEmpresa", "IdGrupo"),
	FOREIGN KEY("IdEmpresa") REFERENCES "Empresas" ("IdEmpresa"),
	FOREIGN KEY("IdGrupo") REFERENCES "GruposTrabajo" ("IdGrupo")
);

CREATE TABLE "Perfiles" (
	"IdPerfil" INTEGER NOT NULL, 
	"NombrePerfil" VARCHAR(100) NOT NULL, 
	"EsAdministrador" BOOLEAN NOT NULL DEFAULT 0, 

	PRIMARY KEY ("IdPerfil"), 
	UNIQUE ("NombrePerfil")
);

CREATE TABLE "TiposTicket" (
	"IdTipoTicket" INTEGER NOT NULL, 
	"NombreTipo" VARCHAR(100) NOT NULL, 
	PRIMARY KEY ("IdTipoTicket"), 
	UNIQUE ("NombreTipo")
);

CREATE TABLE "Usuarios" (
	"IdUsuario" INTEGER NOT NULL, 
	"Usuario" VARCHAR(100), 
	"NombreCompleto" VARCHAR(200), 
	"Correo" VARCHAR(200), 
	"PasswordHash" VARCHAR(500), 
	"Activo" BOOLEAN NOT NULL DEFAULT 1, 
	"MostrarEnListas" BOOLEAN NOT NULL DEFAULT 1,
	"IdPerfil" INTEGER, 
	"IdEmpresa" INTEGER, 
	"IdGrupo" INTEGER,
	PRIMARY KEY ("IdUsuario"), 
	UNIQUE ("Usuario"),
	FOREIGN KEY("IdPerfil") REFERENCES "Perfiles" ("IdPerfil"),
	FOREIGN KEY("IdEmpresa") REFERENCES "Empresas" ("IdEmpresa"),
	FOREIGN KEY("IdGrupo") REFERENCES "GruposTrabajo" ("IdGrupo")
);

CREATE TABLE "Tickets" (
	"IdTicket" INTEGER NOT NULL, 
	"FechaApertura" DATETIME, 
	"FechaCierre" DATETIME, 
	"Titulo" VARCHAR(300), 
	"Descripcion" TEXT, 
	"TotalHH" NUMERIC(10, 2), 
	"Estado" VARCHAR(30), 
	"UsuarioCreacion" INTEGER, 
	"IdTipoTicket" INTEGER, 
	PRIMARY KEY ("IdTicket"), 
	FOREIGN KEY("UsuarioCreacion") REFERENCES "Usuarios" ("IdUsuario"),
	FOREIGN KEY("IdTipoTicket") REFERENCES "TiposTicket" ("IdTipoTicket")
);

CREATE TABLE "SlaConfig" (
	"IdSlaConfig" INTEGER NOT NULL,
	"IdEmpresa" INTEGER NOT NULL,
	"IdGrupo" INTEGER NOT NULL,
	"IdTipoTicket" INTEGER NOT NULL,
	"TipoSla" VARCHAR(10) NOT NULL,
	"TiempoRespuestaMinutos" INTEGER NOT NULL,
	"PorcentajeVerde" INTEGER NOT NULL DEFAULT 70,
	"PorcentajeAmarillo" INTEGER NOT NULL DEFAULT 30,
	"Es24x7" BOOLEAN NOT NULL DEFAULT 0,
	"LunesJuevesActivo" BOOLEAN NOT NULL DEFAULT 0,
	"LunesJuevesHoraInicio" VARCHAR(5) NOT NULL DEFAULT '09:00',
	"LunesJuevesHoraFin" VARCHAR(5) NOT NULL DEFAULT '18:00',
	"ViernesActivo" BOOLEAN NOT NULL DEFAULT 0,
	"ViernesHoraInicio" VARCHAR(5) NOT NULL DEFAULT '09:00',
	"ViernesHoraFin" VARCHAR(5) NOT NULL DEFAULT '18:00',
	"Activo" BOOLEAN NOT NULL DEFAULT 1,
	PRIMARY KEY ("IdSlaConfig"),
	UNIQUE ("IdEmpresa", "IdGrupo", "IdTipoTicket"),
	CHECK ("TipoSla" IN ('ALTO', 'MEDIO', 'BAJO')),
	CHECK ("TiempoRespuestaMinutos" > 0),
	FOREIGN KEY("IdEmpresa") REFERENCES "Empresas" ("IdEmpresa"),
	FOREIGN KEY("IdGrupo") REFERENCES "GruposTrabajo" ("IdGrupo"),
	FOREIGN KEY("IdTipoTicket") REFERENCES "TiposTicket" ("IdTipoTicket")
);