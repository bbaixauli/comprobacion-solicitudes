"""Comprueba las firmas electrónicas de los PDF recibidos antes de que se comprobaran (#48)."""

from django.core.management.base import BaseCommand

from solicitudes.models import Fichero
from solicitudes.tasks import comprobar_firmas


class Command(BaseCommand):
    help = "Comprueba las firmas electrónicas de los PDF procesados que aún no se han comprobado."

    def add_arguments(self, parser):
        parser.add_argument(
            "--todos", action="store_true", help="Vuelve a comprobar también los ya comprobados."
        )

    def handle(self, *args, todos=False, **opciones):
        ficheros = Fichero.objects.filter(formato="pdf", estado=Fichero.Estado.PROCESADO)
        if not todos:
            ficheros = ficheros.filter(firmas__isnull=True, firmas_error="")
        total = firmados = errores = 0
        for fichero in ficheros.exclude(archivo="").iterator():
            comprobar_firmas(fichero)
            fichero.save(update_fields=["firmas", "firmas_error"])
            total += 1
            firmados += bool(fichero.firmas)
            errores += bool(fichero.firmas_error)
        self.stdout.write(
            f"PDF comprobados: {total}; con firma electrónica: {firmados}; "
            f"no se han podido comprobar: {errores}"
        )
