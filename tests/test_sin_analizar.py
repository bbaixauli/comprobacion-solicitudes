"""Ficheros que se reciben sin analizar, asignados a un tipo por su extensión (#47)."""

import io
from types import SimpleNamespace

import openpyxl
import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from procrastinate.contrib.django.models import ProcrastinateJob

from api.views import _datos
from configuracion import excel
from configuracion.models import DocumentoEsperado, TipoDocumento
from solicitudes import informes, revision
from solicitudes.ingesta import ingestar_zip
from solicitudes.models import Documento, Fichero, Solicitud
from solicitudes.tasks import extraer_envio

from .test_ingesta import PDF, hacer_zip

pytestmark = pytest.mark.django_db
NUMERO = "2026-001234-000001"
# Un .ite es un ZIP con un XML y documentos.
ITE = hacer_zip({"ite.xml": b"<ite/>", "informe.pdf": PDF}).getvalue()


@pytest.fixture
def archivo_ite(tipo):
    t = TipoDocumento.objects.create(nombre="Archivo .ite", extensiones="ite")
    DocumentoEsperado.objects.create(tipo_expediente=tipo, tipo_documento=t, obligatorio=True)
    return t


@pytest.fixture
def usuario(crear_usuario):
    return crear_usuario("ana", "gestor")


def recibir(usuario, ficheros, nombre=f"{NUMERO}.zip"):
    envio = ingestar_zip(hacer_zip(ficheros), nombre, usuario)
    extraer_envio(envio.pk)
    envio.refresh_from_db()
    return envio


def analisis_encolados():
    return ProcrastinateJob.objects.filter(task_name__endswith="analizar_documento").count()


# --- Configuración


@pytest.mark.parametrize(
    ("valor", "guardado"),
    [(".ITE, bc3", "ite bc3"), ("ite ite", "ite"), ("  ", ""), ("ite;dwg", "ite dwg")],
)
def test_extensiones_normalizadas(db, valor, guardado):
    t = TipoDocumento(nombre="X", extensiones=valor)
    t.full_clean()
    assert t.extensiones == guardado


@pytest.mark.parametrize("valor", ["pdf", "ite PNG", "zip", "ít", "a.b", "muy-larga"])
def test_extensiones_no_validas(db, valor):
    with pytest.raises(ValidationError):
        TipoDocumento(nombre="X", extensiones=valor).full_clean()


def test_cada_extension_de_un_solo_tipo(archivo_ite):
    with pytest.raises(ValidationError, match="ya es de «Archivo .ite»"):
        TipoDocumento(nombre="Otro ite", extensiones="bc3 ITE").full_clean()
    archivo_ite.full_clean()  # el propio tipo no choca consigo mismo


# --- Recepción


def test_ite_en_un_zip_cuenta_como_aportado(archivo_ite, usuario):
    envio = recibir(usuario, {"obra/informe.ite": ITE})
    f = Fichero.objects.get()
    assert f.estado == Fichero.Estado.SIN_ANALIZAR and f.formato == ""
    d = f.documentos.get()
    assert (d.estado, d.tipo, d.tipo_nombre) == ("analizado", archivo_ite, "Archivo .ite")
    assert d.motivo == "Reconocido por su extensión .ite" and d.sin_analizar
    r = revision.revisar(envio)
    assert r.faltan == [] and not r.provisional and r.ficheros_sin_leer == []
    assert Solicitud.objects.get().estado == Solicitud.Estado.REVISABLE
    assert analisis_encolados() == 0
    assert _datos(envio, SimpleNamespace(pk=-1))["ficheros"] == {"sin_analizar": 1}


@pytest.mark.parametrize(
    ("nombre", "contenido"),
    [("informe.ite", b"<xml>no es un zip</xml>"), ("informe.bc3", ITE), ("informe", ITE)],
)
def test_lo_que_no_encaja_queda_sin_procesar(archivo_ite, usuario, nombre, contenido):
    envio = recibir(usuario, {nombre: contenido})
    f = Fichero.objects.get()
    assert f.estado == Fichero.Estado.NO_PROCESADO and not f.documentos.exists()
    assert revision.revisar(envio).provisional


def test_extension_en_mayusculas(archivo_ite, usuario):
    recibir(usuario, {"INFORME.ITE": ITE})
    assert Fichero.objects.get().estado == Fichero.Estado.SIN_ANALIZAR


def test_el_mismo_ite_otra_vez_es_un_duplicado(archivo_ite, usuario):
    recibir(usuario, {"informe.ite": ITE})
    recibir(usuario, {"informe.ite": ITE, "otro.pdf": PDF})
    duplicado = Fichero.objects.get(envio__version=2, ruta_original="informe.ite")
    assert duplicado.estado == Fichero.Estado.DUPLICADO
    assert Documento.objects.filter(fichero__ruta_original="informe.ite").count() == 1


def test_ite_suelto_en_anadir_documentacion(archivo_ite, usuario, gestor):
    recibir(usuario, {"a.pdf": PDF})
    ruta = f"/solicitudes/{NUMERO}/aportar/"
    r = gestor.post(ruta, {"ficheros": [SimpleUploadedFile("informe.ite", ITE)]}, follow=True)
    assert "Documentación recibida" in r.content.decode()
    falso = SimpleUploadedFile("falso.ite", b"no es un zip")
    r = gestor.post(ruta, {"ficheros": [falso]}, follow=True)
    assert "falso.ite: este tipo de fichero no se admite" in r.content.decode()


# --- Pantallas


@pytest.fixture
def documento(archivo_ite, usuario):
    recibir(usuario, {"informe.ite": ITE})
    return Documento.objects.get()


def test_pantalla_del_documento(documento, gestor):
    html = gestor.get(f"/documentos/{documento.pk}/").content.decode()
    assert "Recibido sin analizar" in html and f"/ficheros/{documento.fichero_id}/pdf/" in html
    assert "Analizar de nuevo" not in html and "Ver texto" not in html
    detalle = gestor.get(f"/solicitudes/{NUMERO}/").content.decode()
    assert "Recibido sin analizar" in detalle


def test_se_descarga_como_adjunto(documento, gestor):
    r = gestor.get(f"/ficheros/{documento.fichero_id}/pdf/")
    assert r.status_code == 200 and r["Content-Type"] == "application/octet-stream"
    assert r["Content-Disposition"].startswith("attachment") and b"".join(r) == ITE
    assert gestor.get(f"/ficheros/{documento.fichero_id}/separar/").status_code == 404


def test_no_se_analiza_nunca(documento, gestor):
    r = gestor.post(f"/documentos/{documento.pk}/analizar/", follow=True).content.decode()
    assert "se recibe sin analizar" in r
    r = gestor.post(f"/solicitudes/{NUMERO}/analizar/", follow=True).content.decode()
    assert "Se volverán a analizar 0 documentos" in r
    assert analisis_encolados() == 0


def test_corregir_el_tipo_sin_analizar(documento, gestor, tipo):
    otro = TipoDocumento.objects.create(nombre="Informe ITE")
    DocumentoEsperado.objects.create(tipo_expediente=tipo, tipo_documento=otro)
    ruta = f"/documentos/{documento.pk}/tipo/"
    r = gestor.post(ruta, {"tipo": otro.pk}, follow=True).content.decode()
    assert "Tipo corregido" in r and "Se extraerán" not in r
    documento.refresh_from_db()
    assert documento.tipo_efectivo == otro and documento.estado == "analizado"
    r = gestor.post(ruta, {"deshacer": "1"}, follow=True).content.decode()
    assert "Vuelve a tener el tipo que le da su extensión" in r
    documento.refresh_from_db()
    assert documento.tipo_efectivo.nombre == "Archivo .ite"
    assert analisis_encolados() == 0


def test_en_el_informe(documento):
    datos = informes.instantanea(documento.fichero.envio)
    [esperado] = datos["esperados"]
    [d] = esperado["documentos"]
    assert d["sin_analizar"] is True
    assert informes.tabla(datos)[0]["documentos"][0]["origen"] == "reconocido por su extensión"
    texto = informes.variables(datos, "marca")["documentos"]
    assert "tipo por su extensión; contenido no analizado" in texto


def test_los_demas_documentos_no_cambian_en_la_instantanea(crear_fichero, dni):
    f = crear_fichero(estado="procesado", num_paginas=1)
    Documento.objects.create(fichero=f, tipo=dni, tipo_nombre="DNI", estado="analizado")
    datos = informes.instantanea(f.envio)
    assert all("sin_analizar" not in d for e in datos["esperados"] for d in e["documentos"])


# --- Excel


def test_excel_con_extensiones(archivo_ite):
    hc = openpyxl.load_workbook(io.BytesIO(excel.exportar("documentos")))
    filas = list(hc[excel.DOCUMENTOS].iter_rows(values_only=True))
    assert filas[0][-1] == "Extensiones sin analizar"
    assert ("Archivo .ite", None, "No", None, "ite") in filas


def test_un_libro_anterior_sin_la_columna_se_importa(db):
    hc = openpyxl.load_workbook(io.BytesIO(excel.exportar(None)))
    hoja = hc[excel.DOCUMENTOS]
    hoja.delete_cols(5)
    hoja.append(["Archivo .ite", "", "No", ""])
    salida = io.BytesIO()
    hc.save(salida)
    excel.importar(salida)
    assert TipoDocumento.objects.get().extensiones == ""


def test_importar_extensiones_repetidas(archivo_ite):
    hc = openpyxl.load_workbook(io.BytesIO(excel.exportar(None)))
    hc[excel.DOCUMENTOS].append(["Otro", "", "No", "", "ite"])
    salida = io.BytesIO()
    hc.save(salida)
    with pytest.raises(excel.ErrorImportacion) as e:
        excel.importar(salida)
    assert "ya es de «Archivo .ite»" in str([x.mensaje for x in e.value.errores])
