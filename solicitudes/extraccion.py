"""Lee un PDF o imagen no confiable. Se ejecuta como subproceso, sin Django ni acceso a secretos.

    python -m solicitudes.extraccion info FICHERO
    python -m solicitudes.extraccion pagina FICHERO NUMERO IMAGEN
    python -m solicitudes.extraccion imagen FICHERO NUMERO IMAGEN
    python -m solicitudes.extraccion llm FICHERO NUMERO JPEG LADO
    python -m solicitudes.extraccion girar IMAGEN GRADOS DESTINO
    python -m solicitudes.extraccion firmas FICHERO
    python -m solicitudes.extraccion firmas_cms FICHERO

Escribe JSON en la salida estándar. Con «pagina», genera IMAGEN si hace falta OCR.
"""

import json
import resource
import sys

import pypdfium2 as pdfium
import pypdfium2.raw as c

from solicitudes import imagenes
from solicitudes.formatos import BYTES, detectar

MEMORIA = 3 * 1024**3
PPP = 300
PPP_VISOR = 110
MAX_PIXELES = 25_000_000
# Proporción de la página cubierta por imágenes y caracteres de texto nativo.
COBERTURA_PARCIAL = 0.15  # un DNI pegado en un texto
COBERTURA_TOTAL = 0.5  # una página escaneada
# Un escaneado con sello de firma o CSV tiene algo de texto; con una capa de OCR previa, mucho.
TEXTO_SELLO = 500
TEXTO_MINIMO = 20


class ErrorPDF(Exception):
    pass


def abrir(ruta):
    try:
        pdf = pdfium.PdfDocument(ruta)
    except pdfium.PdfiumError as e:
        if getattr(e, "err_code", None) == c.FPDF_ERR_PASSWORD:
            raise ErrorPDF("El PDF está protegido con contraseña") from e
        raise ErrorPDF("El PDF está dañado o no se puede leer") from e
    if len(pdf) == 0:
        raise ErrorPDF("El PDF no tiene páginas")
    # Sin esto no se ven los valores de los formularios rellenables.
    pdf.init_forms()
    return pdf


def cargar_pagina(pdf, numero):
    try:
        pagina = pdf[numero - 1]
        # Integra campos de formulario y sellos en el contenido. Solo en memoria.
        if c.FPDFPage_Flatten(pagina, c.FLAT_NORMALDISPLAY) == c.FLATTEN_SUCCESS:
            pagina.close()
            pagina = pdf[numero - 1]
        return pagina
    except pdfium.PdfiumError as e:
        raise ErrorPDF("La página está dañada") from e


def cobertura_imagenes(pagina):
    x0, y0, x1, y1 = pagina.get_bbox()
    total = (x1 - x0) * (y1 - y0)
    if total <= 0:
        return 0.0
    cubierto = 0.0
    for objeto in pagina.get_objects(filter=[c.FPDF_PAGEOBJ_IMAGE], max_depth=5):
        try:
            a, b, d, e = objeto.get_bounds()
        except pdfium.PdfiumError:
            continue
        cubierto += max(0, min(d, x1) - max(a, x0)) * max(0, min(e, y1) - max(b, y0))
    return min(1.0, cubierto / total)


def necesita_ocr(caracteres, cobertura, vacia):
    if vacia:
        return False
    if cobertura >= COBERTURA_TOTAL:
        return caracteres < TEXTO_SELLO
    # Con imágenes parciales se reconoce siempre. Sin ellas, solo si casi no hay texto:
    # puede estar dibujado como trazos.
    return cobertura >= COBERTURA_PARCIAL or caracteres < TEXTO_MINIMO


def leer_pagina(ruta, numero, imagen):
    pdf = abrir(ruta)
    pagina = cargar_pagina(pdf, numero)
    try:
        texto = pagina.get_textpage().get_text_bounded()
        cobertura = cobertura_imagenes(pagina)
        vacia = next(iter(pagina.get_objects(max_depth=5)), None) is None
    except pdfium.PdfiumError as e:
        raise ErrorPDF("La página está dañada") from e
    caracteres = sum(ch.isalnum() for ch in texto)
    ocr = necesita_ocr(caracteres, cobertura, vacia)
    if ocr:
        dibujar(pagina, imagen, PPP, gris=True)
    return {"texto": texto, "ocr": ocr, "cobertura": round(cobertura, 3)}


def dibujar(pagina, imagen, ppp, gris):
    ancho, alto = pagina.get_size()
    escala = min(ppp / 72, (MAX_PIXELES / max(ancho * alto, 1)) ** 0.5)
    pagina.render(scale=escala, grayscale=gris).to_pil().save(imagen)


def ver_pagina(ruta, numero, imagen):
    pdf = abrir(ruta)
    try:
        dibujar(cargar_pagina(pdf, numero), imagen, PPP_VISOR, gris=False)
    except pdfium.PdfiumError as e:
        raise ErrorPDF("La página está dañada") from e
    return {}


def ver_para_llm(ruta, numero, imagen, lado):
    pdf = abrir(ruta)
    pagina = cargar_pagina(pdf, numero)
    try:
        ancho, alto = pagina.get_size()
        im = pagina.render(scale=lado / max(ancho, alto, 1)).to_pil().convert("RGB")
    except pdfium.PdfiumError as e:
        raise ErrorPDF("La página está dañada") from e
    im.save(imagen, "JPEG", quality=85)


def _firmas(ruta, para_validar=False):
    """Firmas electrónicas del PDF. Un PDF que pyHanko no entiende no tiene firmas legibles."""
    from solicitudes import firmas

    try:
        return {"firmas": firmas.para_validar(ruta) if para_validar else firmas.analizar(ruta)}
    except Exception:  # noqa: BLE001 — contenido no confiable: cualquier fallo es un PDF raro
        return {"error": "No se han podido leer las firmas del PDF"}


def main(args):
    resource.setrlimit(resource.RLIMIT_AS, (MEMORIA, MEMORIA))
    orden, ruta = args[0], args[1]
    try:
        if orden == "girar":
            imagenes.girar(ruta, int(args[2]), args[3])
            resultado = {}
        elif orden == "firmas":
            resultado = _firmas(ruta)
        elif orden == "firmas_cms":
            resultado = _firmas(ruta, para_validar=True)
        else:
            with open(ruta, "rb") as f:
                formato = detectar(f.read(BYTES))
            es_imagen = formato not in ("", "pdf")
            if orden == "info":
                total = imagenes.numero_paginas(ruta, formato) if es_imagen else len(abrir(ruta))
                resultado = {"paginas": total}
            elif orden == "llm":
                lado = int(args[4])
                if es_imagen:
                    imagenes.para_llm(ruta, formato, int(args[2]), args[3], lado)
                else:
                    ver_para_llm(ruta, int(args[2]), args[3], lado)
                resultado = {}
            elif es_imagen:
                dibujar_imagen = imagenes.para_visor if orden == "imagen" else imagenes.para_ocr
                dibujar_imagen(ruta, formato, int(args[2]), args[3])
                resultado = {"texto": "", "ocr": True, "imagen": True}
            elif orden == "imagen":
                resultado = ver_pagina(ruta, int(args[2]), args[3])
            else:
                resultado = leer_pagina(ruta, int(args[2]), args[3])
    except (ErrorPDF, imagenes.ErrorImagen) as e:
        resultado = {"error": str(e)}
    # ASCII: los caracteres problemáticos (sustitutos sueltos) llegan escapados.
    print(json.dumps(resultado))


if __name__ == "__main__":
    main(sys.argv[1:])
