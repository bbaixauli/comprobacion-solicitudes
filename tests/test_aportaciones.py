import io
import threading
import zipfile

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from procrastinate.contrib.django.models import ProcrastinateJob

from configuracion.models import (
    DocumentoEsperado,
    LimitesSubida,
    TipoDocumento,
    TipoExpediente,
)
from solicitudes import informes, revision
from solicitudes.ingesta import aportar
from solicitudes.models import (
    CorreccionValor,
    Documento,
    Envio,
    Fichero,
    Solicitud,
    SolicitudQuerySet,
)
from solicitudes.tasks import extraer_envio

from .test_ingesta import NOMBRE, PDF, almacenados, hacer_zip, ingerir

pytestmark = pytest.mark.django_db
# En las pruebas de migración, estas aplicaciones no retroceden.
ACTUALES = ("cuentas", "configuracion")
RUTA = "/solicitudes/2026-001234-000001/"


def subido(nombre, contenido=PDF):
    return SimpleUploadedFile(nombre, contenido)


def zip_subido(ficheros=None, nombre="doc.zip"):
    return subido(nombre, hacer_zip(ficheros).getvalue())


@pytest.fixture
def usuario(crear_usuario):
    return crear_usuario("ana", "gestor")


@pytest.fixture
def tipos(tipo):
    r = {}
    for nombre in ("DNI", "Padrón"):
        r[nombre] = TipoDocumento.objects.create(nombre=nombre)
        DocumentoEsperado.objects.create(tipo_expediente=tipo, tipo_documento=r[nombre])
    return r


def clasificar(envio, **tipos):
    """Simula el análisis: ruta sin extensión -> tipo."""
    for nombre, tipo in tipos.items():
        f = envio.ficheros.get(ruta_original=f"{nombre}.pdf")
        Fichero.objects.filter(pk=f.pk).update(estado="procesado", num_paginas=1)
        Documento.objects.create(
            fichero=f, estado="analizado", tipo=tipo, tipo_nombre=tipo.nombre if tipo else ""
        )
    envio.solicitud.recalcular_estado()


def faltan(envio):
    return [str(e.esperado.tipo_documento) for e in revision.revisar(envio).faltan]


@pytest.fixture
def inicial(tipos, usuario):
    envio = ingerir(usuario, {"dni.pdf": PDF})
    clasificar(envio, dni=tipos["DNI"])
    return envio


# --- Añadir o sustituir


def test_anadir_completa_y_conserva(inicial, tipos, usuario):
    assert faltan(inicial) == ["Padrón"]
    dos = ingerir(usuario, {"padron.pdf": PDF + b"2"})
    clasificar(dos, padron=tipos["Padrón"])
    assert faltan(dos) == [] and faltan(inicial) == ["Padrón"]
    assert dos.solicitud.estado == "revisable"


def test_sustituir_descarta_lo_anterior(inicial, tipos, usuario):
    dos = ingerir(usuario, {"padron.pdf": PDF + b"2"}, sustituye=True)
    clasificar(dos, padron=tipos["Padrón"])
    assert faltan(dos) == ["DNI"]
    assert Documento.objects.count() == 2  # no se borra nada


def test_anadir_tras_sustituir(inicial, tipos, usuario):
    ingerir(usuario, {"x.txt": b"x"}, sustituye=True)
    tres = ingerir(usuario, {"padron.pdf": PDF + b"2"})
    clasificar(tres, padron=tipos["Padrón"])
    assert [e.version for e in tres.solicitud.vigentes()] == [2, 3]
    assert faltan(tres) == ["DNI"]


def test_una_aportacion_fallida_no_altera_lo_recibido(inicial, usuario):
    for sustituye in (False, True):
        e = ingerir(usuario, {"b.pdf": PDF + b"2"}, sustituye=sustituye)
        Fichero.objects.filter(envio=e).delete()
        Envio.objects.filter(pk=e.pk).update(estado="error", error="Roto")
    s = Solicitud.objects.get()
    s.recalcular_estado()
    assert s.estado == "revisable" and [e.version for e in s.vigentes()] == [1]
    assert faltan(s.envio_actual) == ["Padrón"]


def test_todas_fallidas(tipo, usuario):
    e = ingerir(usuario)
    Envio.objects.update(estado="error")
    e.solicitud.recalcular_estado()
    assert Solicitud.objects.get().estado == "error"


def test_mientras_se_analiza_la_anterior(inicial, usuario):
    Documento.objects.update(estado="analizando")
    dos = ingerir(usuario, {"x.txt": b"x"})
    assert Solicitud.objects.get().estado == "procesando"
    Documento.objects.update(estado="analizado")
    dos.solicitud.recalcular_estado()
    assert Solicitud.objects.get().estado == "revisable"


def test_aportacion_sin_extraer_todavia(inicial, usuario):
    """Termina algo anterior mientras la nueva espera en la cola."""
    aportar(inicial.solicitud, [subido("b.pdf", PDF + b"2")], usuario)
    inicial.solicitud.recalcular_estado()
    assert Solicitud.objects.get().estado == "procesando"


def test_lo_sustituido_en_curso_no_bloquea(inicial, usuario):
    Documento.objects.update(estado="analizando")
    Fichero.objects.update(estado="procesando")
    ingerir(usuario, {"x.txt": b"x"}, sustituye=True)
    assert Solicitud.objects.get().estado == "revisable"


def test_las_correcciones_y_los_informes_no_cambian(inicial, tipos, usuario, gestor):
    d = Documento.objects.get()
    CorreccionValor.objects.create(
        documento=d, tipo_documento=tipos["DNI"], clave="x", etiqueta="X", tipo="texto",
        valor="mío", usuario=usuario,
    )  # fmt: skip
    i = informes.preparar(inicial.solicitud, usuario)
    i.estado = "listo"
    i.save()
    antes = informes.tabla_texto(i.datos)
    dos = ingerir(usuario, {"padron.pdf": PDF + b"2"})
    clasificar(dos, padron=tipos["Padrón"])
    i.refresh_from_db()
    assert informes.tabla_texto(i.datos) == antes and informes.desactualizado(i)
    assert "han cambiado" in gestor.get(f"/informes/{i.pk}/").content.decode()
    assert CorreccionValor.objects.get().valor == "mío"


def test_la_tabla_indica_la_aportacion(inicial, tipos, usuario):
    assert "aportación" not in informes.tabla_texto(informes.instantanea(inicial))
    dos = ingerir(usuario, {"padron.pdf": PDF + b"2"})
    clasificar(dos, padron=tipos["Padrón"])
    assert "dni.pdf (detectado; aportación 1)" in informes.tabla_texto(informes.instantanea(dos))


def test_un_informe_usa_la_ultima_aportacion_valida(inicial, usuario):
    Envio.objects.create(
        solicitud=inicial.solicitud, version=2, sha256="a" * 64, usuario=usuario, estado="error"
    )
    assert informes.preparar(inicial.solicitud, usuario).envio == inicial


def test_analizar_todo_incluye_las_vigentes(inicial, tipos, usuario, gestor):
    dos = ingerir(usuario, {"padron.pdf": PDF + b"2"})
    clasificar(dos, padron=tipos["Padrón"])
    r = gestor.post(RUTA + "analizar/", follow=True)
    assert "analizar 2 documentos" in r.content.decode()


# --- Ficheros idénticos


def test_fichero_ya_aportado(inicial, usuario):
    dos = ingerir(usuario, {"copia.pdf": PDF, "nuevo.pdf": PDF + b"2"})
    copia = dos.ficheros.get(ruta_original="copia.pdf")
    assert copia.estado == "duplicado"
    assert copia.duplicado_de.ruta_original == "dni.pdf"
    assert dos.ficheros.get(ruta_original="nuevo.pdf").estado == "pendiente"
    with copia.archivo.open() as f:
        assert f.read() == PDF


def test_un_duplicado_no_hace_provisional_ni_bloquea(inicial, usuario, gestor):
    dos = ingerir(usuario, {"copia.pdf": PDF})
    assert Solicitud.objects.get().estado == "revisable"
    assert not revision.revisar(dos).provisional
    assert "Ya aportado en la aportación 1" in gestor.get(RUTA).content.decode()


@pytest.mark.parametrize("estado", ["error", "duplicado"])
def test_no_es_duplicado_de_lo_que_no_sirve(inicial, usuario, estado):
    Fichero.objects.update(estado=estado)
    assert ingerir(usuario, {"copia.pdf": PDF}).ficheros.get().estado == "pendiente"


def test_no_es_duplicado_si_sustituye_o_esta_sustituido(inicial, usuario):
    dos = ingerir(usuario, {"copia.pdf": PDF}, sustituye=True)
    assert dos.ficheros.get().estado == "pendiente"
    tres = ingerir(usuario, {"otra.pdf": PDF})
    assert tres.ficheros.get().duplicado_de == dos.ficheros.get()


def test_no_es_duplicado_de_otra_solicitud(inicial, usuario):
    from solicitudes.ingesta import ingestar_zip

    e = ingestar_zip(hacer_zip({"a.pdf": PDF}), "2026-001234-000002.zip", usuario)
    extraer_envio(e.pk)
    assert Fichero.objects.get(envio=e).estado == "pendiente"


# --- Ficheros sueltos


def extraer_todo():
    for e in Envio.objects.filter(estado="pendiente"):
        extraer_envio(e.pk)


def test_aportar_sueltos_y_zip(inicial, usuario):
    s = inicial.solicitud
    creados = aportar(
        s,
        [
            subido("a.pdf", PDF + b"1"),
            zip_subido({"z.pdf": PDF + b"3"}),
            subido("a.pdf", PDF + b"2"),
        ],
        usuario,
    )
    extraer_todo()
    assert [e.version for e in creados] == [2, 3]
    assert [f.ruta_original for f in creados[0].ficheros.all()] == ["z.pdf"]
    assert [f.ruta_original for f in creados[1].ficheros.all()] == ["a (2).pdf", "a.pdf"]
    assert creados[1].nombre_original == "a.pdf, a.pdf"
    with creados[1].ficheros.get(ruta_original="a.pdf").archivo.open() as f:
        assert f.read() == PDF + b"1"


def test_sustituir_con_varios_paquetes(inicial, usuario):
    """Solo la primera sustituye: la segunda no debe descartar a la primera."""
    aportar(inicial.solicitud, [zip_subido(), subido("b.pdf", PDF + b"2")], usuario, True)
    extraer_todo()
    assert [e.version for e in inicial.solicitud.vigentes()] == [2, 3]


@pytest.mark.parametrize(
    ("ficheros", "mensaje"),
    [
        ([subido("a.pdf", b"<html>")], "a.pdf: este tipo de fichero no se admite"),
        ([subido("a.docx", b"PK\x03\x04")], "no se admite"),
        ([subido("a.exe", b"MZ")], "no se admite"),
        ([subido("a.pdf", b"")], "no se admite"),
        ([subido("a.zip", b"no")], "a.zip: El fichero no es un ZIP"),
        ([zip_subido({"../a.pdf": PDF})], "rutas no permitidas"),
        ([zip_subido(nombre="2026-001234-000009.zip")], "corresponde a otro expediente"),
        ([subido("b.pdf", PDF + b"x"), subido("a.exe", b"MZ")], "no se admite"),
        ([zip_subido(), subido("a.zip", b"no")], "no es un ZIP"),
    ],
)
def test_aportacion_rechazada_no_deja_nada(inicial, gestor, datos, ficheros, mensaje):
    for f in ficheros:
        f.seek(0)
    guardados, tareas = len(almacenados(datos)), ProcrastinateJob.objects.count()
    r = gestor.post(RUTA + "aportar/", {"ficheros": ficheros}, follow=True)
    assert mensaje in r.content.decode()
    assert Envio.objects.count() == 1 and Solicitud.objects.get().estado == "revisable"
    assert len(almacenados(datos)) == guardados and ProcrastinateJob.objects.count() == tareas


def test_limites(inicial, gestor):
    LimitesSubida(pk=1, max_ficheros=1).save()
    sueltos = [subido("b.pdf", PDF + b"1"), subido("c.pdf", PDF + b"2")]
    r = gestor.post(RUTA + "aportar/", {"ficheros": sueltos}, follow=True).content.decode()
    assert "más de 1 ficheros" in r
    LimitesSubida(pk=1, max_zip_mb=1).save()
    grande = subido("g.pdf", PDF + b"x" * 1_500_000)
    r = gestor.post(
        RUTA + "aportar/", {"ficheros": [grande, subido("b.pdf", PDF + b"1")]}, follow=True
    ).content.decode()
    assert "g.pdf supera el máximo de" in r
    assert Envio.objects.count() == 1  # todo o nada


def test_varios_que_juntos_superan_el_limite(inicial, gestor):
    LimitesSubida(pk=1, max_zip_mb=1).save()
    sueltos = [subido(f"{n}.pdf", PDF + bytes([n]) * 700_000) for n in range(2)]
    r = gestor.post(RUTA + "aportar/", {"ficheros": sueltos}, follow=True).content.decode()
    assert "supera el máximo de 1 MB. Divídelo en varios ZIP." in r and Envio.objects.count() == 1


def test_tipo_inactivo(inicial, gestor):
    TipoExpediente.objects.update(activo=False)
    r = gestor.post(RUTA + "aportar/", {"ficheros": [subido("b.pdf")]}, follow=True)
    assert "no está activo" in r.content.decode()


@pytest.mark.parametrize(
    ("modo", "sustituye"), [(None, False), ("anadir", False), ("sustituir", True)]
)
def test_modo_por_defecto(inicial, gestor, modo, sustituye):
    datos = {"ficheros": [subido("b.pdf", PDF + b"2")]} | ({"modo": modo} if modo else {})
    r = gestor.post(RUTA + "aportar/", datos, follow=True)
    assert "Documentación recibida" in r.content.decode()
    assert Envio.objects.get(version=2).sustituye is sustituye


@pytest.mark.parametrize("datos", [{}, {"modo": "raro", "ficheros": [subido("b.pdf")]}])
def test_formulario_invalido(inicial, gestor, datos):
    gestor.post(RUTA + "aportar/", datos)
    assert Envio.objects.count() == 1


@pytest.mark.parametrize(("modo", "sustituye"), [("", False), ("sustituir", True)])
def test_subida_general(inicial, gestor, modo, sustituye):
    gestor.post("/subir/", {"ficheros": [zip_subido(nombre=NOMBRE)], "modo": modo})
    assert Envio.objects.get(version=2).sustituye is sustituye


def test_subida_general_de_varios_del_mismo_expediente(inicial, gestor):
    ficheros = [zip_subido(nombre=NOMBRE), zip_subido(nombre="2026-001234-000001_2.zip")]
    gestor.post("/subir/", {"ficheros": ficheros, "modo": "sustituir"})
    extraer_todo()
    assert [e.version for e in inicial.solicitud.vigentes()] == [2, 3]


def test_el_paquete_es_un_zip_normal(inicial, usuario):
    aportar(inicial.solicitud, [subido("ñandú.pdf", PDF + b"1")], usuario)
    with Envio.objects.first().archivo.open() as f:
        with zipfile.ZipFile(io.BytesIO(f.read())) as z:
            assert z.namelist() == ["ñandú.pdf"]


@pytest.mark.django_db(transaction=True)
def test_aportaciones_simultaneas(datos, crear_usuario):
    TipoExpediente.objects.create(codigo="001234", nombre="x")
    usuario = crear_usuario("ana", "gestor")
    ingerir(usuario)
    errores, salida = [], threading.Barrier(4)

    def trabajar(n):
        try:
            salida.wait()
            aportar(Solicitud.objects.get(), [subido(f"{n}.pdf", PDF + bytes([n]))], usuario)
        except Exception as e:
            errores.append(e)
        finally:
            connection.close()

    hilos = [threading.Thread(target=trabajar, args=(n,)) for n in range(4)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    extraer_todo()
    assert errores == []
    assert [e.version for e in Solicitud.objects.get().vigentes()] == [1, 2, 3, 4, 5]


# --- Reemplazos


@pytest.fixture
def dos_dni(inicial, tipos, usuario):
    dos = ingerir(usuario, {"dni2.pdf": PDF + b"2"})
    clasificar(dos, dni2=tipos["DNI"])
    viejo, nuevo = Documento.objects.order_by("pk")
    return viejo, nuevo


def marcar(gestor, d, otro=None, **datos):
    datos |= {"por": otro.pk} if otro else {}
    return gestor.post(f"/documentos/{d.pk}/reemplazar/", datos, follow=True).content.decode()


def test_reemplazar_y_deshacer(dos_dni, gestor):
    viejo, nuevo = dos_dni
    envio = nuevo.fichero.envio
    assert "marcado como reemplazado" in marcar(gestor, viejo, nuevo)
    r = revision.revisar(envio)
    assert r.esperados[0].documentos == [nuevo] and r.reemplazados == [viejo]
    viejo.refresh_from_db()
    assert viejo.reemplazado_usuario.username == "gestor"
    assert "<h2>Reemplazados</h2>" in gestor.get(RUTA).content.decode()
    assert "dni.pdf" not in informes.tabla_texto(informes.instantanea(envio))
    marcar(gestor, viejo, deshacer="")
    assert len(revision.revisar(envio).esperados[0].documentos) == 2


def test_reemplazado_sin_analizar_no_es_provisional(dos_dni, gestor):
    viejo, nuevo = dos_dni
    Documento.objects.filter(pk=viejo.pk).update(estado="error")
    assert revision.revisar(nuevo.fichero.envio).provisional
    marcar(gestor, viejo, nuevo)
    assert not revision.revisar(nuevo.fichero.envio).provisional


def test_no_se_forman_ciclos(dos_dni, gestor):
    viejo, nuevo = dos_dni
    assert "Elige en la lista el documento" in marcar(gestor, viejo, viejo)
    marcar(gestor, viejo, nuevo)
    assert "Elige en la lista el documento" in marcar(gestor, nuevo, viejo)
    nuevo.refresh_from_db()
    assert nuevo.reemplazado_por is None


@pytest.mark.parametrize("por", ["", "x", "-1", "999999", "٣", "9" * 30])
def test_reemplazo_invalido(dos_dni, gestor, por):
    r = gestor.post(f"/documentos/{dos_dni[0].pk}/reemplazar/", {"por": por}, follow=True)
    assert "Elige en la lista el documento" in r.content.decode()


def test_no_se_reemplaza_por_uno_de_otra_solicitud(dos_dni, gestor, usuario):
    from solicitudes.ingesta import ingestar_zip

    e = ingestar_zip(hacer_zip({"a.pdf": PDF}), "2026-001234-000002.zip", usuario)
    extraer_envio(e.pk)
    ajeno = Documento.objects.create(fichero=Fichero.objects.get(envio=e), estado="analizado")
    assert "Elige en la lista el documento" in marcar(gestor, dos_dni[0], ajeno)


def test_si_el_que_reemplaza_no_contaba_todavia_el_anterior_cuenta(dos_dni, gestor):
    viejo, nuevo = dos_dni
    marcar(gestor, viejo, nuevo)
    assert faltan(viejo.fichero.envio) == ["Padrón"]


# --- Pantalla y permisos


def test_detalle_con_aportaciones(inicial, usuario, gestor):
    ingerir(usuario, {"x.txt": b"x"})
    r = gestor.get(RUTA).content.decode()
    assert r.count("<td>Vigente</td>") == 2 and "Añadir documentación" in r
    assert "aportación 1, " in r
    ingerir(usuario, {"y.txt": b"y"}, sustituye=True)
    r = gestor.get(RUTA).content.decode()
    assert r.count("<td>Sustituida</td>") == 2 and "sustituye a las anteriores" in r
    r = gestor.get(RUTA + "?version=2").content.decode()
    assert "<td>Posterior</td>" in r and "Añadir documentación" not in r
    assert "x.txt" in r and "y.txt" not in r


def test_error_de_una_aportacion_visible(inicial, usuario, gestor):
    Envio.objects.create(
        solicitud=inicial.solicitud, version=2, sha256="a" * 64, usuario=usuario,
        estado="error", error="El ZIP está roto",
    )  # fmt: skip
    r = gestor.get(RUTA).content.decode()
    assert "El ZIP está roto" in r and "dni.pdf" in r


def test_lo_no_visible(inicial, gestor, monkeypatch):
    monkeypatch.setattr(SolicitudQuerySet, "visibles_para", lambda self, u: self.none())
    assert gestor.post(RUTA + "aportar/", {"ficheros": [subido("b.pdf")]}).status_code == 404
    d = Documento.objects.get()
    assert gestor.post(f"/documentos/{d.pk}/reemplazar/", {"por": 1}).status_code == 404
    assert Envio.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_migracion_conserva_la_sustitucion():
    from django.db.migrations.executor import MigrationExecutor

    try:
        e = MigrationExecutor(connection)
        e.migrate([("solicitudes", "0008_valoracion")])
        actuales = [n for n in e.loader.graph.leaf_nodes() if n[0] in ACTUALES]
        v = e.loader.project_state([("solicitudes", "0008_valoracion"), *actuales]).apps
        t = v.get_model("configuracion", "TipoExpediente").objects.create(
            codigo="001234", nombre="x"
        )
        s = v.get_model("solicitudes", "Solicitud").objects.create(
            numero="2026-001234-000001", tipo=t
        )
        u = v.get_model("cuentas", "Usuario").objects.create(username="u")
        for n in (1, 2):
            v.get_model("solicitudes", "Envio").objects.create(
                solicitud=s, version=n, sha256="a" * 64, usuario=u, estado="extraido"
            )
    finally:
        e = MigrationExecutor(connection)
        e.migrate(e.loader.graph.leaf_nodes())
    assert [x.version for x in Solicitud.objects.get().vigentes()] == [2]
