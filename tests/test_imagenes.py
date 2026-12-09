import difflib
import io
import struct
import subprocess
import sys
import zlib

import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo
from pillow_heif import register_heif_opener

from configuracion.models import LimitesSubida
from solicitudes import imagenes, ocr
from solicitudes.formatos import TIPOS, detectar
from solicitudes.ingesta import aportar
from solicitudes.models import Documento, Envio, Fichero, Solicitud
from solicitudes.tasks import analizar_documento, extraer_envio, procesar_fichero

from . import pdfs
from .test_analisis import CITA_NIF, NADA, clasificacion, responder
from .test_ingesta import NOMBRE, PDF, hacer_zip, ingestar_zip

pytestmark = pytest.mark.django_db
# En las pruebas de migración, estas aplicaciones no retroceden.
ACTUALES = ("cuentas", "configuracion")
register_heif_opener()
RUTA = "/solicitudes/2026-001234-000001/"
# Un NIF que leen bien las distintas versiones de Tesseract.
CORTO = ["DNI 11111111H", "CADUCIDAD 2030"]


def codificar(im, formato="PNG", **opciones):
    b = io.BytesIO()
    im.save(b, formato, **opciones)
    return b.getvalue()


def documento(modo="RGB", **opciones):
    return pdfs.imagen(**opciones).convert(modo)


FORMATOS = {"jpeg": "JPEG", "png": "PNG", "tiff": "TIFF", "webp": "WEBP", "heif": "HEIF"}


@pytest.fixture
def leer(tmp_path):
    def leer(contenido, numero=1):
        ruta = tmp_path / "x"
        ruta.write_bytes(contenido)
        nativo, reconocido = ocr.leer_pagina(ruta, numero, tmp_path)
        assert not list(tmp_path.glob("*.png"))
        assert nativo == ""
        return reconocido

    return leer


@pytest.fixture
def procesar(tipo, crear_usuario):
    def procesar(**ficheros):
        contenido = {k.replace("__", "."): v for k, v in ficheros.items()}
        envio = ingestar_zip(hacer_zip(contenido), NOMBRE, crear_usuario("ana", "gestor"))
        extraer_envio(envio.pk)
        for f in envio.ficheros.all():
            procesar_fichero(f.pk)
        return {f.ruta_original: f for f in envio.ficheros.all()}

    return procesar


# --- Reconocer el formato


@pytest.mark.parametrize("formato", FORMATOS)
def test_detectar(formato):
    im = Image.new("RGB", (64, 64), "white")
    assert detectar(codificar(im, FORMATOS[formato])[:1024]) == formato
    assert formato in TIPOS


@pytest.mark.parametrize(
    "contenido",
    [b"", b"GIF89a", b"BM", b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"%!PS-Adobe",
     b"RIFF\0\0\0\0WAVE", b"\0\0\0\x18ftypmp42", b"\0\0\0\x18ftypavif", b"\x89PNG", b"PK\x03\x04",
     b"MZ", b"<html>"],
)  # fmt: skip
def test_no_se_admite(contenido):
    assert detectar(contenido) == ""


def test_pdf_con_algo_delante():
    assert detectar(b"\n\n%PDF-1.7") == "pdf"


# --- OCR


@pytest.mark.parametrize("formato", FORMATOS)
def test_texto_de_cada_formato(leer, formato):
    assert "SOLICITUD DE AYUDA" in leer(codificar(documento(), FORMATOS[formato]))


@pytest.mark.parametrize("modo", ["1", "L", "P", "RGBA", "LA", "CMYK"])
def test_modos_de_color(leer, modo):
    formato = "JPEG" if modo == "CMYK" else "PNG"
    assert "SOLICITUD DE AYUDA" in leer(codificar(documento(modo), formato))


def test_imagen_de_16_bits(leer):
    im = pdfs.imagen().point(lambda v: v * 200, "I").convert("I;16")
    assert "SOLICITUD DE AYUDA" in leer(codificar(im))


def test_imagen_de_16_bits_poco_contrastada(leer):
    """Todo por encima de 255: sin ajustar el rango quedaría en blanco."""
    im = pdfs.imagen().point(lambda v: v * 100 + 20000, "I").convert("I;16")
    assert "SOLICITUD DE AYUDA" in leer(codificar(im))


def test_fondo_transparente_se_ve_blanco(leer):
    """Texto negro sobre transparente: sin fondo quedaría negro sobre negro."""
    gris = pdfs.imagen()
    im = Image.new("RGBA", gris.size, (0, 0, 0, 0))
    im.putalpha(gris.point(lambda v: 255 - v))
    assert "SOLICITUD DE AYUDA" in leer(codificar(im))


@pytest.mark.parametrize("orientacion", [1, 3, 6, 8])
def test_orientacion_exif(leer, orientacion):
    grados = {1: 0, 3: 180, 6: 90, 8: 270}[orientacion]
    exif = Image.Exif()
    exif[0x0112] = orientacion
    im = documento().rotate(grados, expand=True)
    assert "SOLICITUD DE AYUDA" in leer(codificar(im, "JPEG", exif=exif))


@pytest.mark.parametrize("grados", [0, 90, 180, 270])
@pytest.mark.parametrize("lineas", [pdfs.PARRAFO, CORTO], ids=["texto", "poco texto"])
def test_girada_sin_exif(leer, grados, lineas):
    im = pdfs.imagen(lineas, 1200, 800, tam=60 if lineas is CORTO else 28)
    texto = leer(codificar(im.rotate(grados, expand=True, fillcolor=255), "JPEG"))
    assert ("CADUCIDAD" if lineas is CORTO else "SOLICITUD DE AYUDA") in texto


def test_poca_resolucion(leer):
    """Sin ampliarla, la similitud ronda el 50 %."""
    im = documento().resize((250, 354), Image.Resampling.LANCZOS)
    texto = " ".join(leer(codificar(im, "JPEG", quality=95)).split())
    assert difflib.SequenceMatcher(None, " ".join(pdfs.PARRAFO), texto).ratio() > 0.8


@pytest.mark.parametrize(
    ("tamano", "esperado"),
    [((250, 354), (750, 1062)), ((699, 500), (2097, 1500)), ((700, 500), (700, 500)),
     ((1200, 800), (1200, 800)), ((10000, 5000), (7071, 3536))],
)  # fmt: skip
def test_tamano_para_el_ocr(tmp_path, tamano, esperado):
    """Ampliar una imagen con letra legible empeora la lectura."""
    ruta, destino = tmp_path / "a", tmp_path / "b.png"
    ruta.write_bytes(codificar(Image.new("L", tamano)))
    imagenes.para_ocr(ruta, "png", 1, destino)
    with Image.open(destino) as im:
        assert im.size == esperado


def test_foto_en_color_con_fondo(leer):
    fondo = Image.new("RGB", (2200, 3000), (90, 60, 30))
    fondo.paste(documento(), (270, 330))
    assert "SOLICITUD DE AYUDA" in leer(codificar(fondo, "JPEG", quality=70))


def test_sin_texto(leer):
    assert len(leer(codificar(Image.new("RGB", (800, 600), "white")))) < 10


def test_imagen_minima(leer):
    assert leer(codificar(Image.new("RGB", (1, 1)))) is not None


def test_tiff_de_varias_paginas(leer, procesar):
    paginas = [documento(), documento(lineas=["SEGUNDA PAGINA DEL DOCUMENTO"] * 4)]
    contenido = codificar(paginas[0], "TIFF", save_all=True, append_images=paginas[1:])
    f = procesar(a__tif=contenido)["a.tif"]
    assert (f.estado, f.num_paginas, f.formato) == ("procesado", 2, "tiff")
    assert "SOLICITUD DE AYUDA" in f.paginas.get(numero=1).texto
    assert "SEGUNDA PAGINA" in f.paginas.get(numero=2).texto
    assert f.documentos.count() == 1


@pytest.mark.parametrize("formato", ["PNG", "WEBP"])
def test_animada_solo_el_primer_fotograma(procesar, formato):
    fotogramas = [documento(), Image.new("RGB", (1654, 2339), "white")]
    contenido = codificar(fotogramas[0], formato, save_all=True, append_images=fotogramas[1:])
    f = procesar(a__img=contenido)["a.img"]
    assert f.num_paginas == 1 and "SOLICITUD DE AYUDA" in f.paginas.get().texto


def test_limite_de_paginas(procesar):
    LimitesSubida(pk=1, max_paginas=1).save()
    im = Image.new("L", (50, 50))
    f = procesar(a__tif=codificar(im, "TIFF", save_all=True, append_images=[im]))["a.tif"]
    assert "más de 1 páginas" in f.error


# --- Contenido hostil o dañado


def bomba_png(ancho, alto):
    def bloque(tipo, datos):
        return (
            struct.pack(">I", len(datos)) + tipo + datos
            + struct.pack(">I", zlib.crc32(tipo + datos))
        )  # fmt: skip

    cabecera = struct.pack(">IIBBBBB", ancho, alto, 8, 2, 0, 0, 0)
    datos = zlib.compress(b"\0" * 1000)
    return (
        b"\x89PNG\r\n\x1a\n" + bloque(b"IHDR", cabecera) + bloque(b"IDAT", datos)
        + bloque(b"IEND", b"")
    )  # fmt: skip


@pytest.mark.parametrize("lado", [10001, 14500, 60000])
def test_bomba(procesar, lado):
    f = procesar(bomba__png=bomba_png(lado, lado), buena__png=codificar(documento()))
    assert f["bomba.png"].estado == "error" and "demasiado grande" in f["bomba.png"].error
    assert f["buena.png"].estado == "procesado"


def test_pagina_gigante_dentro_de_un_tiff(procesar):
    pequena, grande = Image.new("1", (50, 50)), Image.new("1", (12000, 9000))
    contenido = codificar(
        pequena, "TIFF", save_all=True, append_images=[grande], compression="group4"
    )
    f = procesar(a__tif=contenido)["a.tif"]
    assert f.estado == "error" and f.error.endswith("páginas: 2")
    assert "demasiado grande" in f.paginas.get(numero=2).error


@pytest.mark.parametrize("formato", FORMATOS)
def test_imagen_truncada(procesar, formato):
    contenido = codificar(documento(), FORMATOS[formato])
    f = procesar(a__img=contenido[: len(contenido) // 3])["a.img"]
    assert f.estado == "error"
    assert "dañada" in f.error or "dañada" in f.paginas.get().error


@pytest.mark.parametrize(
    "inicio", [b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"II*\0", b"MM\0*", b"RIFF\0\0\0\0WEBP",
               b"\0\0\0\x18ftypheic"]
)  # fmt: skip
def test_solo_la_cabecera(procesar, inicio):
    f = procesar(a__img=inicio + b"basura" * 50)["a.img"]
    assert f.estado == "error" and "dañada" in f.error


def test_la_extension_no_importa(procesar):
    f = procesar(falso__pdf=codificar(documento(), "JPEG"), falso__jpg=b"<html>", real__jpg=PDF)
    assert (f["falso.pdf"].estado, f["falso.pdf"].formato) == ("procesado", "jpeg")
    assert (f["falso.jpg"].estado, f["falso.jpg"].formato) == ("no_procesado", "")
    assert f["real.jpg"].formato == "pdf"


def test_solo_se_usa_el_decodificador_del_formato(tmp_path):
    """Un fichero no puede hacer que Pillow pruebe otros formatos."""
    ruta = tmp_path / "x"
    ruta.write_bytes(codificar(Image.new("RGB", (10, 10)), "BMP"))
    with pytest.raises(imagenes.ErrorImagen):
        imagenes.abrir(ruta, "png")


def test_se_procesa_en_el_subproceso(monkeypatch, leer):
    """El proceso principal no decodifica la imagen."""
    monkeypatch.setattr(Image, "open", lambda *a, **k: pytest.fail("decodificada fuera"))
    contenido = pdfs.imagen()
    b = io.BytesIO()
    contenido.save(b, "PNG")
    assert "SOLICITUD" in leer(b.getvalue())


def test_memoria_limitada(tmp_path):
    codigo = (
        "import solicitudes.extraccion as e\n"
        "e.imagenes.para_ocr = lambda *a: bytearray(4 * 1024**3)\n"
        "import sys; e.main(['pagina', sys.argv[1], '1', 'x'])"
    )
    ruta = tmp_path / "a"
    ruta.write_bytes(codificar(Image.new("L", (9, 9))))
    r = subprocess.run(  # noqa: S603
        [sys.executable, "-c", codigo, str(ruta)], capture_output=True, text=True
    )
    assert "MemoryError" in r.stderr


# --- Original, metadatos y visor


def con_metadatos():
    exif = Image.Exif()
    exif[0x010E] = "SECRETO-EXIF"
    exif.get_ifd(0x8825)[1] = "N"
    return codificar(documento(), "JPEG", exif=exif, comment=b"SECRETO-COMENTARIO")


def test_el_original_no_cambia_y_se_descarga(procesar, gestor):
    contenido = con_metadatos()
    f = procesar(a__jpg=contenido)["a.jpg"]
    r = gestor.get(f"/ficheros/{f.pk}/pdf/")
    assert b"".join(r.streaming_content) == contenido
    assert r["Content-Type"] == "image/jpeg"
    assert r["Content-Disposition"] == 'attachment; filename="a.jpg"'


def test_el_visor_no_lleva_metadatos(procesar, gestor):
    f = procesar(a__jpg=con_metadatos())["a.jpg"]
    r = gestor.get(f"/ficheros/{f.pk}/paginas/1/")
    assert r["Content-Type"] == "image/png" and b"SECRETO" not in r.content
    im = Image.open(io.BytesIO(r.content))
    assert max(im.size) <= 1600 and not im.getexif()


@pytest.mark.parametrize(("orientacion", "apaisada"), [(1, False), (6, True)])
def test_el_visor_respeta_la_orientacion_exif(tmp_path, orientacion, apaisada):
    exif = Image.Exif()
    exif[0x0112] = orientacion
    ruta, destino = tmp_path / "a", tmp_path / "b.png"
    ruta.write_bytes(codificar(documento(), "JPEG", exif=exif))
    imagenes.para_visor(ruta, "jpeg", 1, destino)
    with Image.open(destino) as im:
        assert (im.width > im.height) is apaisada


def test_metadatos_de_png_y_perfil(tmp_path):
    info = PngInfo()
    info.add_text("Comentario", "SECRETO")
    ruta, destino = tmp_path / "a", tmp_path / "b.png"
    ruta.write_bytes(codificar(documento(), pnginfo=info, icc_profile=b"SECRETO"))
    for funcion in (imagenes.para_visor, imagenes.para_ocr):
        funcion(ruta, "png", 1, destino)
        assert b"SECRETO" not in destino.read_bytes()


def test_los_metadatos_no_llegan_al_llm(config, servidor, dni, procesar):
    responder(servidor, clasificacion(f"d{dni.pk}"), {"nif": NADA, "caducidad": NADA})
    f = procesar(a__jpg=con_metadatos())["a.jpg"]
    analizar_documento(f.documentos.get().pk)
    enviado = str([p[2] for p in servidor.peticiones])
    assert "SOLICITUD DE AYUDA" in enviado and "SECRETO" not in enviado


# --- Recorrido completo


def test_dni_fotografiado(config, servidor, dni, procesar, gestor):
    responder(
        servidor, clasificacion(f"d{dni.pk}"),
        {"nif": CITA_NIF | {"valor": "11111111H", "cita": "DNI 11111111H"}, "caducidad": NADA},
    )  # fmt: skip
    im = pdfs.imagen(CORTO, 1200, 800, tam=60).rotate(90, expand=True, fillcolor=255)
    f = procesar(dni__jpg=codificar(im, "JPEG"))["dni.jpg"]
    assert (f.estado, f.formato, f.num_paginas) == ("procesado", "jpeg", 1)
    assert f.paginas.get().origen == "ocr"
    analizar_documento(f.documentos.get().pk)
    v = f.documentos.get().valores.get(clave="nif")
    assert v.valor == "11111111H" and v.cita_verificada
    assert Solicitud.objects.get().estado == "revisable"
    assert gestor.get(f"/documentos/{f.documentos.get().pk}/").status_code == 200


def test_aportar_una_imagen_suelta(tipo, crear_usuario, gestor):
    from django.core.files.uploadedfile import SimpleUploadedFile

    usuario = crear_usuario("ana", "gestor")
    ingestar_zip(hacer_zip({"x.txt": b"x"}), NOMBRE, usuario)
    contenido = codificar(Image.new("RGB", (50, 50)), "WEBP")
    aportar(Solicitud.objects.get(), [SimpleUploadedFile("foto.webp", contenido)], usuario)
    envio = Envio.objects.first()
    extraer_envio(envio.pk)
    f = envio.ficheros.get()
    assert (f.ruta_original, f.estado, f.formato) == ("foto.webp", "pendiente", "webp")


# --- Imágenes recibidas antes de esta fase


@pytest.fixture
def anterior(crear_fichero, datos):
    def anterior(contenido, estado="no_procesado"):
        datos.mkdir(exist_ok=True)
        (datos / "guardado").write_bytes(contenido)
        from hashlib import sha256

        return crear_fichero(
            ruta_original="foto.jpg", archivo="guardado", estado=estado,
            sha256=sha256(contenido).hexdigest(),
        )  # fmt: skip

    return anterior


def test_procesar_una_imagen_anterior(anterior, gestor):
    f = anterior(codificar(documento(), "JPEG"))
    assert '<button>Procesar<span class="oculto">' in gestor.get(RUTA).content.decode()
    gestor.post(f"/ficheros/{f.pk}/reintentar/")
    f.refresh_from_db()
    assert (f.estado, f.formato) == ("pendiente", "jpeg")
    procesar_fichero(f.pk)
    f.refresh_from_db()
    assert f.estado == "procesado" and Documento.objects.count() == 1


@pytest.mark.parametrize("contenido", [b"hola", b""])
def test_lo_no_admitido_no_se_procesa(anterior, gestor, contenido):
    f = anterior(contenido)
    assert "<button>Procesar<span" not in gestor.get(RUTA).content.decode()
    r = gestor.post(f"/ficheros/{f.pk}/reintentar/", follow=True)
    assert "Solo se pueden reintentar" in r.content.decode()
    assert Fichero.objects.get().estado == "no_procesado"


def test_fichero_desaparecido_del_disco(anterior, gestor, datos):
    anterior(b"x")
    (datos / "guardado").unlink()
    assert gestor.get(RUTA).status_code == 200


@pytest.mark.parametrize("estado", ["pendiente", "procesando", "procesado", "duplicado"])
def test_solo_se_procesa_lo_pendiente(anterior, gestor, estado):
    f = anterior(codificar(documento(), "JPEG"), estado)
    assert not f.se_puede_reintentar
    gestor.post(f"/ficheros/{f.pk}/reintentar/")
    assert Fichero.objects.get().estado == estado


def test_el_pdf_conserva_su_resultado(procesar):
    f = procesar(a__pdf=pdfs.pdf(pdfs.textual, pdfs.escaneada))["a.pdf"]
    assert f.formato == "pdf"
    assert list(f.paginas.values_list("origen", flat=True)) == ["nativo", "ocr"]


def test_migracion_marca_los_pdf(transactional_db):
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    try:
        e = MigrationExecutor(connection)
        e.migrate([("solicitudes", "0010_reemplazos")])
        actuales = [n for n in e.loader.graph.leaf_nodes() if n[0] in ACTUALES]
        v = e.loader.project_state([("solicitudes", "0010_reemplazos"), *actuales]).apps
        t = v.get_model("configuracion", "TipoExpediente").objects.create(codigo="001234")
        s = v.get_model("solicitudes", "Solicitud").objects.create(
            numero="2026-001234-000001", tipo=t
        )
        u = v.get_model("cuentas", "Usuario").objects.create(username="u")
        envio = v.get_model("solicitudes", "Envio").objects.create(
            solicitud=s, version=1, sha256="a" * 64, usuario=u
        )
        for ruta, estado, archivo in (
            ("a", "procesado", "a"), ("b", "no_procesado", "b"), ("c", "error", ""),
        ):  # fmt: skip
            v.get_model("solicitudes", "Fichero").objects.create(
                envio=envio, ruta_original=ruta, estado=estado, archivo=archivo,
                sha256="a" * 64 if archivo else "",
            )  # fmt: skip
    finally:
        e = MigrationExecutor(connection)
        e.migrate(e.loader.graph.leaf_nodes())
    assert dict(Fichero.objects.values_list("ruta_original", "formato")) == {
        "a": "pdf", "b": "", "c": ""
    }  # fmt: skip
