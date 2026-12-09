"""Mide el acierto con expedientes reales etiquetados. No guarda documentos ni resultados."""

import io
import json
import tempfile
import zipfile
from collections import defaultdict
from functools import partial
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from config import formato
from configuracion.llm import LLMNoDisponible
from configuracion.models import ConfigLLM, LimitesSubida, TipoExpediente
from solicitudes import analisis, ocr, separacion
from solicitudes.ingesta import ErrorIngesta, numero_expediente, revisar_zip
from solicitudes.vision import Vision


class Command(BaseCommand):
    help = (
        "Compara el análisis con CARPETA/etiquetas.json: "
        '{"expediente.zip": {"ruta.pdf": {"tipo": "DNI", "campos": {"nif": "12345678Z"}}}}. '
        "Usa null como tipo si no es ninguno, y como campo si no aparece. "
        "Las rutas son las de la aplicación y los valores, los normalizados."
    )

    def add_arguments(self, parser):
        parser.add_argument("carpeta", type=Path)
        parser.add_argument("--minimo-tipos", type=float, default=0, help="Porcentaje exigido")
        parser.add_argument("--minimo-campos", type=float, default=0, help="Porcentaje exigido")

        parser.add_argument(
            "--vision",
            choices=ConfigLLM.Vision.values,
            help="Usa este modo en lugar del configurado, para comparar",
        )

    def handle(self, carpeta, **opciones):
        carpeta = carpeta.resolve()
        if carpeta.is_relative_to(Path(settings.BASE_DIR).resolve()):
            raise CommandError("La carpeta no puede estar dentro del repositorio")
        config = ConfigLLM.actual()
        if config is None:
            raise CommandError("El LLM no está configurado")
        config.vision = opciones["vision"] or config.vision
        try:
            etiquetas = json.loads((carpeta / "etiquetas.json").read_text())
        except (OSError, ValueError) as e:
            raise CommandError(f"No se puede leer etiquetas.json: {e}") from e

        tipos, campos = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])
        inventados = errores = 0
        separados = [0, 0]
        for nombre, documentos in etiquetas.items():
            for ruta, esperado in documentos.items():
                try:
                    r = self.analizar(carpeta / nombre, ruta, config)
                except (LLMNoDisponible, ocr.ErrorLectura, ErrorIngesta, OSError, KeyError) as e:
                    self.stderr.write(f"{nombre}/{ruta}: {e}")
                    errores += 1
                    r = None
                if "inicios" in esperado:
                    separados[1] += 1
                    separados[0] += r is not None and (r.inicios or [1]) == esperado["inicios"]
                    continue
                obtenido = r and r.tipo and r.tipo.nombre
                cuenta = tipos[esperado["tipo"] or "(otro)"]
                cuenta[1] += 1
                cuenta[0] += r is not None and obtenido == esperado["tipo"]
                valores = {v.clave: v for v in r.valores} if r else {}
                for clave, valor in esperado.get("campos", {}).items():
                    v = valores.get(clave)
                    cuenta = campos[f"{esperado['tipo']}.{clave}"]
                    cuenta[1] += 1
                    cuenta[0] += r is not None and (v.valor if v else "") == (valor or "")
                    inventados += bool(v and v.literal and not v.cita_verificada)
        total_tipos = self.tabla("Tipos", tipos)
        total_campos = self.tabla("Campos", campos)
        if separados[1]:
            self.stdout.write(f"Separación: {separados[0]} de {separados[1]}")
        self.stdout.write(f"Valores sin respaldo en el documento: {inventados}")
        self.stdout.write(f"Documentos con error: {errores}")
        if total_tipos < opciones["minimo_tipos"] or total_campos < opciones["minimo_campos"]:
            raise CommandError("No se alcanza el mínimo exigido")

    def analizar(self, ruta_zip, ruta, config):
        tipo = TipoExpediente.objects.filter(codigo=numero_expediente(ruta_zip.name)[5:11]).first()
        if tipo is None:
            raise ErrorIngesta("Tipo de expediente no configurado")
        contenido = io.BytesIO(ruta_zip.read_bytes())
        entradas = dict(revisar_zip(contenido, LimitesSubida.actual()))
        with tempfile.TemporaryDirectory() as carpeta, zipfile.ZipFile(contenido) as z:
            pdf = Path(carpeta) / "documento.pdf"
            pdf.write_bytes(z.read(entradas[ruta]))
            paginas, con_imagen = [], []
            for n in range(1, ocr.numero_paginas(pdf) + 1):
                textos = ocr.leer_pagina(pdf, n, carpeta)
                if config.vision == ConfigLLM.Vision.SIEMPRE or textos[1] is not None:
                    con_imagen.append(n)
                paginas.append((n, "\n\n".join(t for t in textos if t)))
            vision = None
            if config.vision != ConfigLLM.Vision.NUNCA:
                vision = Vision(
                    con_imagen, lambda n: ocr.imagen_llm(pdf, n, config.lado_imagen), config
                )
            esperados = tipo.esperados.select_related("tipo_documento")
            separar = None
            if len(paginas) > 1:
                separar = partial(separacion.detectar, paginas, config, lambda x: None, vision)
            return analisis.analizar(paginas, esperados, config, vision=vision, separar=separar)

    def tabla(self, titulo, cuentas):
        bien = sum(c[0] for c in cuentas.values())
        total = sum(c[1] for c in cuentas.values())
        porcentaje = 100 * bien / total if total else 100.0
        self.stdout.write(f"{titulo}: {bien} de {total} ({formato.porcentaje(porcentaje, 1)})")
        for nombre, (aciertos, casos) in sorted(cuentas.items()):
            self.stdout.write(f"  {nombre}: {aciertos} de {casos}")
        return porcentaje
