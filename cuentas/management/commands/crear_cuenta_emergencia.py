from getpass import getpass

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from cuentas.models import Usuario


class Command(BaseCommand):
    help = "Crea una cuenta local con perfil de administración, o cambia su contraseña."

    def add_arguments(self, parser):
        parser.add_argument("usuario")

    def handle(self, usuario, **opciones):
        existente = Usuario.objects.filter(username__iexact=usuario).first()
        if existente and not existente.es_local:
            raise CommandError("Ese nombre pertenece a una cuenta de Active Directory. Elige otro.")
        cuenta = existente or Usuario(username=usuario)
        clave = getpass("Contraseña: ")
        if clave != getpass("Repite la contraseña: "):
            raise CommandError("Las contraseñas no coinciden. Vuelve a escribirlas.")
        try:
            validate_password(clave, cuenta)
        except ValidationError as e:
            raise CommandError(" ".join(e.messages)) from e
        cuenta.set_password(clave)
        cuenta.rol = Usuario.Rol.ADMIN
        cuenta.is_active = True
        cuenta.full_clean()
        cuenta.save()
        self.stdout.write("Cuenta de emergencia lista")
