"""Acceso a Active Directory. No conoce los modelos de usuario de Django."""

import logging
import tempfile
import uuid
from contextlib import contextmanager
from dataclasses import dataclass

import ldap
from ldap.filter import escape_filter_chars

from config.diagnostico import Informe, diagnosticar_ldap
from config.tls import contexto, pem_completo

from .cifrado import ErrorCifrado
from .models import ConfigLDAP, Usuario

log = logging.getLogger(__name__)
# Regla de AD que sigue los grupos anidados.
EN_CADENA = "1.2.840.113556.1.4.1941"
ATRIBUTOS = ["objectGUID", "sAMAccountName", "givenName", "sn", "mail"]


class DirectorioNoDisponible(Exception):
    """El mensaje se muestra al administrador: no debe contener secretos."""


@dataclass
class Persona:
    guid: uuid.UUID
    usuario: str
    nombre: str
    apellidos: str
    correo: str
    rol: str


@contextmanager
def _errores():
    try:
        yield
    except ErrorCifrado as e:
        raise DirectorioNoDisponible(str(e)) from e
    except ldap.INVALID_CREDENTIALS as e:
        raise DirectorioNoDisponible(
            "La cuenta o la contraseña de enlace no son correctas. Revísalas."
        ) from e
    except ldap.NO_SUCH_OBJECT as e:
        raise DirectorioNoDisponible("No existe el DN indicado") from e
    except ldap.INVALID_DN_SYNTAX as e:
        raise DirectorioNoDisponible("DN con formato incorrecto") from e
    except (ldap.SERVER_DOWN, ldap.CONNECT_ERROR) as e:
        info = e.args[0].get("info", "") if e.args and isinstance(e.args[0], dict) else ""
        texto = "No se puede conectar con el servidor o su certificado no es válido"
        raise DirectorioNoDisponible(f"{texto}. {info}".strip()) from e
    except (ldap.STRONG_AUTH_REQUIRED, ldap.CONFIDENTIALITY_REQUIRED) as e:
        raise DirectorioNoDisponible(
            "El servidor exige una conexión cifrada o firmada. Usa LDAPS o StartTLS."
        ) from e
    except (ldap.TIMEOUT, ldap.TIMELIMIT_EXCEEDED) as e:
        raise DirectorioNoDisponible("El servidor no ha respondido a tiempo") from e
    except (ldap.LDAPError, ValueError) as e:
        log.warning("Error LDAP: %s", type(e).__name__)
        raise DirectorioNoDisponible(f"Error del directorio ({type(e).__name__})") from e


class Directorio:
    def __init__(self, config: ConfigLDAP):
        self.config = config

    @contextmanager
    def _conexion(self, usuario, clave):
        c = self.config
        # Enlazar con contraseña vacía es un enlace anónimo, que AD da por bueno.
        if not usuario or not clave:
            raise ldap.INVALID_CREDENTIALS({"desc": "vacío"})
        esquema = "ldaps" if c.cifrado == c.Cifrado.LDAPS else "ldap"
        con = ldap.initialize(f"{esquema}://{c.servidor}:{c.puerto}")
        try:
            con.protocol_version = ldap.VERSION3
            con.set_option(ldap.OPT_REFERRALS, 0)
            con.set_option(ldap.OPT_NETWORK_TIMEOUT, float(c.tiempo_maximo))
            con.set_option(ldap.OPT_TIMEOUT, float(c.tiempo_maximo))
            if c.cifrado != c.Cifrado.NINGUNO:
                con.set_option(ldap.OPT_X_TLS_REQUIRE_CERT, ldap.OPT_X_TLS_DEMAND)
                if c.ca_pem.strip():
                    self._ca_propia(con, pem_completo(c.ca_pem, c.ca_sistema))
                else:
                    con.set_option(ldap.OPT_X_TLS_NEWCTX, 0)
            if c.cifrado == c.Cifrado.STARTTLS:
                con.start_tls_s()
            con.simple_bind_s(usuario, clave)
            yield con
        finally:
            con.unbind_ext()

    @staticmethod
    def _ca_propia(con, pem):
        # libldap solo admite la CA como fichero; se lee al crear el contexto TLS.
        with tempfile.NamedTemporaryFile("w", suffix=".pem") as f:
            f.write(pem)
            f.flush()
            con.set_option(ldap.OPT_X_TLS_CACERTFILE, f.name)
            con.set_option(ldap.OPT_X_TLS_NEWCTX, 0)

    def _enlace(self):
        return self._conexion(self.config.usuario_enlace, self.config.clave)

    def _buscar(self, con, usuario):
        """Devuelve (dn, atributos) solo si hay una única coincidencia."""
        atributo = "userPrincipalName" if "@" in usuario else "sAMAccountName"
        filtro = (
            "(&(objectCategory=person)(objectClass=user)"
            f"({atributo}={escape_filter_chars(usuario)}))"
        )
        r = con.search_st(
            self.config.base_dn,
            ldap.SCOPE_SUBTREE,
            filtro,
            ATRIBUTOS,
            timeout=self.config.tiempo_maximo,
        )
        # Las referencias a otros dominios llegan con dn None.
        encontrados = [(dn, a) for dn, a in r if dn]
        return encontrados[0] if len(encontrados) == 1 else None

    def _en_grupo(self, con, dn, grupo):
        filtro = f"(memberOf:{EN_CADENA}:={escape_filter_chars(grupo)})"
        r = con.search_st(dn, ldap.SCOPE_BASE, filtro, ["cn"], timeout=self.config.tiempo_maximo)
        return any(d for d, _ in r)

    def _persona(self, con, dn, atributos):
        def texto(nombre):
            return atributos.get(nombre, [b""])[0].decode("utf-8", "replace")

        rol = Usuario.Rol.NINGUNO
        if self._en_grupo(con, dn, self.config.grupo_admins):
            rol = Usuario.Rol.ADMIN
        elif self._en_grupo(con, dn, self.config.grupo_gestores):
            rol = Usuario.Rol.GESTOR
        return Persona(
            guid=uuid.UUID(bytes_le=atributos["objectGUID"][0]),
            usuario=texto("sAMAccountName").lower(),
            nombre=texto("givenName"),
            apellidos=texto("sn"),
            correo=texto("mail"),
            rol=rol,
        )

    def autenticar(self, usuario, clave):
        """Persona si las credenciales son correctas; None si no lo son."""
        if not usuario or not clave or "\0" in usuario + clave:
            return None
        with _errores(), self._enlace() as con:
            encontrado = self._buscar(con, usuario)
            if encontrado is None:
                return None
            dn, atributos = encontrado
            try:
                with self._conexion(dn, clave):
                    pass
            except ldap.INVALID_CREDENTIALS:  # incluye cuentas deshabilitadas o bloqueadas
                return None
            return self._persona(con, dn, atributos)

    def probar(self, usuario=""):
        """Comprueba enlace, DN base y grupos. Opcionalmente, el rol de un usuario."""
        c = self.config
        with _errores(), self._enlace() as con:
            for nombre, dn in (
                ("DN base", c.base_dn),
                ("grupo con perfil de gestión", c.grupo_gestores),
                ("grupo con perfil de administración", c.grupo_admins),
            ):
                filtro = "(objectClass=*)" if nombre == "DN base" else "(objectClass=group)"
                try:
                    r = con.search_st(
                        dn, ldap.SCOPE_BASE, filtro, ["objectClass"], timeout=c.tiempo_maximo
                    )
                except (ldap.NO_SUCH_OBJECT, ldap.INVALID_DN_SYNTAX, ldap.REFERRAL):
                    r = []
                if not any(d for d, _ in r):
                    raise DirectorioNoDisponible(f"No se encuentra el {nombre}")
            if not usuario:
                return "Conexión correcta"
            encontrado = self._buscar(con, usuario)
            if encontrado is None:
                return "Conexión correcta, pero no se encuentra la cuenta de prueba. Revísala."
            rol = Usuario.Rol(self._persona(con, *encontrado).rol).label
            return f"Conexión correcta. Perfil de {usuario}: {rol}"

    def diagnosticar(self) -> Informe:
        c = self.config
        return diagnosticar_ldap(
            c.servidor,
            c.puerto,
            c.cifrado,
            lambda estricto: contexto(c.ca_pem, c.ca_sistema, estricto),
        )
