"""Valida con @firma las firmas de los PDF ya recibidos (#54)."""

from django.core.management.base import BaseCommand, CommandError

from configuracion.models import ConfigAfirma
from solicitudes.models import Fichero
from solicitudes.tasks import validar_firmas

HECHAS = {"valida", "no_valida", "indeterminada"}


class Command(BaseCommand):
    help = "Valida con @firma las firmas que aún no tienen resultado, o todas con --todos."

    def add_arguments(self, parser):
        parser.add_argument(
            "--todos", action="store_true", help="Vuelve a validar también las ya validadas."
        )

    def handle(self, *args, todos=False, **opciones):
        config = ConfigAfirma.activa()
        if config is None:
            raise CommandError("La validación con @firma no está activada en Administración.")
        total = pendientes = 0
        for fichero in Fichero.objects.filter(formato="pdf").exclude(archivo="").iterator():
            firmas = [f for f in fichero.firmas or [] if not f.get("error")]
            if not firmas:
                continue
            if not todos and all((f.get("afirma") or {}).get("estado") in HECHAS for f in firmas):
                continue
            total += 1
            pendientes += validar_firmas(fichero, config)
        self.stdout.write(
            f"PDF validados con @firma: {total}; con alguna firma pendiente: {pendientes}"
        )
