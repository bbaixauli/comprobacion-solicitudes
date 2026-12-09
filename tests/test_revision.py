import uuid

import pytest
from procrastinate.contrib.django.models import ProcrastinateJob

from configuracion.models import CampoDocumento, DocumentoEsperado, TipoDocumento
from solicitudes import analisis, revision
from solicitudes.models import (
    CorreccionValor,
    Documento,
    Fichero,
    Pagina,
    Solicitud,
    SolicitudQuerySet,
    ValorExtraido,
)
from solicitudes.tasks import analizar_documento, preparar_analisis

from . import pdfs
from .test_analisis import CITA_FECHA, CITA_NIF, NADA, TEXTO, clasificacion, responder

pytestmark = pytest.mark.django_db
DETALLE = "/solicitudes/2026-001234-000001/"


@pytest.fixture
def padron(tipo):
    t = TipoDocumento.objects.create(nombre="Padrón")
    CampoDocumento.objects.create(tipo_documento=t, clave="nif", etiqueta="NIF", tipo="nif")
    DocumentoEsperado.objects.create(tipo_expediente=tipo, tipo_documento=t, obligatorio=True)
    return t


@pytest.fixture
def foto(tipo):
    t = TipoDocumento.objects.create(nombre="Fotografía")
    DocumentoEsperado.objects.create(tipo_expediente=tipo, tipo_documento=t, obligatorio=False)
    return t


@pytest.fixture
def envio(crear_fichero):
    return crear_fichero(estado="procesado", num_paginas=1).envio


@pytest.fixture
def crear(envio):
    def crear(tipo=None, estado="analizado", **otros):
        n = Fichero.objects.count()
        f = Fichero.objects.create(
            envio=envio, ruta_original=f"{n}.pdf", archivo="a", sha256="a" * 64,
            estado="procesado", num_paginas=1,
        )  # fmt: skip
        Pagina.objects.create(fichero=f, numero=1, origen="nativo", texto_nativo=TEXTO)
        return Documento.objects.create(
            fichero=f, tipo=tipo, tipo_nombre=tipo.nombre if tipo else "", estado=estado, **otros
        )

    return crear


@pytest.fixture
def extraido(crear, dni):
    d = crear(dni, analisis=uuid.uuid4(), confianza="alta", motivo="Lo dice")
    ValorExtraido.objects.create(
        documento=d, clave="nif", etiqueta="Nif", tipo="nif", literal="12.345.678-Z",
        valor="12345678Z", pagina=1, cita="NIF: 12.345.678-Z", cita_verificada=True, valido=True,
    )  # fmt: skip
    return d


def faltan(envio):
    return [str(e.esperado.tipo_documento) for e in revision.revisar(envio).faltan]


# --- Documentación que falta


def test_falta_todo_lo_obligatorio(envio, dni, padron, foto):
    assert faltan(envio) == ["DNI", "Padrón"]


def test_falta_uno(envio, crear, dni, padron, foto, gestor):
    crear(dni)
    assert faltan(envio) == ["Padrón"]
    r = gestor.get(DETALLE).content.decode()
    assert "Falta documentación obligatoria" in r and "<li>Padrón</li>" in r
    assert "<li>DNI</li>" not in r


def test_no_falta_nada(envio, crear, dni, padron, foto, gestor):
    crear(dni), crear(padron)
    assert faltan(envio) == []
    assert "Está toda la documentación obligatoria" in gestor.get(DETALLE).content.decode()


def test_duplicados_y_orden(envio, crear, dni, padron):
    uno, dos = crear(dni), crear(dni)
    r = revision.revisar(envio)
    assert r.esperados[0].documentos == [uno, dos] and faltan(envio) == ["Padrón"]


def test_otro_no_cuenta(envio, crear, dni):
    d = crear(None)
    assert faltan(envio) == ["DNI"]
    assert revision.revisar(envio).otros == [d]


def test_tipo_no_esperado_no_cuenta(envio, crear, dni):
    d = crear(TipoDocumento.objects.create(nombre="Ajeno"))
    assert revision.revisar(envio).otros == [d]


@pytest.mark.parametrize("estado", ["pendiente", "analizando", "error"])
def test_sin_analizar_no_cuenta_y_avisa(envio, crear, dni, gestor, estado):
    d = crear(dni, estado=estado)
    r = revision.revisar(envio)
    assert r.sin_clasificar == [d] and r.provisional and faltan(envio) == ["DNI"]
    assert "Puede estar en algún fichero" in gestor.get(DETALLE).content.decode()


@pytest.mark.parametrize("estado", ["pendiente", "procesando", "error", "no_procesado"])
def test_ficheros_sin_leer_hacen_provisional(envio, crear, dni, gestor, estado):
    crear(dni)
    assert not revision.revisar(envio).provisional
    Fichero.objects.create(
        envio=envio, ruta_original="x", archivo="a", sha256="a" * 64, estado=estado
    )
    assert revision.revisar(envio).provisional
    r = gestor.get(DETALLE).content.decode()
    assert "Está toda" not in r and "sin analizar" in r


def test_sin_documentos_configurados(envio, gestor):
    r = gestor.get(DETALLE).content.decode()
    assert "no tiene documentos esperados" in r and "Está toda" not in r


def test_solo_cuenta_la_version_elegida(envio, crear, dni, gestor):
    crear(dni)
    nuevo = envio.solicitud.envios.create(
        version=2, nombre_original="y.zip", sha256="a" * 64, usuario=envio.usuario,
        estado="extraido", sustituye=True,
    )  # fmt: skip
    assert faltan(nuevo) == ["DNI"] and faltan(envio) == []
    assert "Falta documentación" in gestor.get(DETALLE).content.decode()
    vieja = gestor.get(DETALLE + "?version=1").content.decode()
    assert "como quedó tras la aportación 1" in vieja and "Analizar todo" not in vieja


def test_consultas_constantes(envio, crear, dni, django_assert_max_num_queries):
    for _ in range(15):
        crear(dni)
    with django_assert_max_num_queries(10):
        revision.revisar(envio)


# --- Corregir el tipo


def fijar(gestor, d, tipo, **otros):
    return gestor.post(
        f"/documentos/{d.pk}/tipo/", {"tipo": tipo.pk if tipo else ""} | otros, follow=True
    )


def test_corregir_el_tipo_recalcula_lo_que_falta(envio, crear, dni, padron, gestor):
    d = crear(dni, confianza="baja", motivo="Quizá")
    assert faltan(envio) == ["Padrón"]
    r = fijar(gestor, d, padron)
    assert "Se extraerán los datos de nuevo" in r.content.decode()
    # Cuenta de inmediato, sin esperar a la nueva extracción.
    assert faltan(envio) == ["DNI"]
    d.refresh_from_db()
    assert (d.tipo, d.confianza, d.motivo) == (dni, "baja", "Quizá")
    assert (d.tipo_efectivo, d.corregido_por.username) == (padron, "gestor")
    assert d.estado == "pendiente"
    assert ProcrastinateJob.objects.count() == 1


def test_corregir_a_ninguno(envio, crear, dni, gestor):
    d = crear(dni)
    fijar(gestor, d, None)
    analizar_documento(d.pk)
    d.refresh_from_db()
    assert faltan(envio) == ["DNI"] and d.tipo == dni
    assert revision.revisar(envio).otros == [d]


def test_confirmar_no_repite_el_analisis(extraido, dni, gestor):
    r = fijar(gestor, extraido, dni)
    assert "Tipo confirmado" in r.content.decode()
    extraido.refresh_from_db()
    assert extraido.tipo_corregido and extraido.estado == "analizado"
    assert not ProcrastinateJob.objects.exists()


def test_tipo_corregido_extrae_sin_clasificar(
    config,
    servidor,
    crear,
    dni,
    padron,
    gestor,
):
    d = crear(dni, confianza="alta")
    fijar(gestor, d, padron)
    responder(servidor, clasificacion("otro"), {"nif": CITA_NIF})
    analizar_documento(d.pk)
    d.refresh_from_db()
    assert (d.estado, d.tipo, d.tipo_efectivo) == ("analizado", dni, padron)
    assert [x.valor for x in revision.datos(d)] == ["12345678Z"]
    assert len(servidor.peticiones) == 1


def test_el_tipo_corregido_sobrevive_al_reproceso(
    config,
    servidor,
    crear,
    dni,
    padron,
    gestor,
):
    d = crear(None)
    fijar(gestor, d, padron)
    responder(servidor, clasificacion(f"d{dni.pk}"), {"nif": NADA})
    for _ in range(2):
        preparar_analisis(d)
        analizar_documento(d.pk)
    d.refresh_from_db()
    assert d.tipo_efectivo == padron and d.tipo is None


def test_volver_a_detectar(config, servidor, crear, dni, padron, gestor):
    d = crear(None)
    fijar(gestor, d, padron)
    Documento.objects.update(estado="analizado")
    fijar(gestor, d, None, deshacer="")
    responder(servidor, clasificacion(f"d{dni.pk}"), {"nif": NADA, "caducidad": NADA})
    analizar_documento(d.pk)
    d.refresh_from_db()
    assert (d.tipo_corregido, d.tipo_efectivo, d.corregido_por) == (False, dni, None)


def test_tipo_corregido_con_el_llm_caido(envio, crear, padron, gestor):
    d = crear(None)
    fijar(gestor, d, padron)
    analizar_documento(d.pk)
    d.refresh_from_db()
    assert d.estado == "error"
    assert faltan(envio) == []  # lo ha dicho una persona
    r = gestor.get(f"/documentos/{d.pk}/").content.decode()
    assert 'name="campo-nif"' in r  # se puede rellenar a mano


@pytest.mark.parametrize("valor", ["999999", "x", "-1"])
def test_tipo_invalido(crear, dni, gestor, valor):
    d = crear(dni)
    gestor.post(f"/documentos/{d.pk}/tipo/", {"tipo": valor})
    assert not Documento.objects.get().tipo_corregido


def test_tipo_de_otro_expediente(crear, dni, gestor):
    d = crear(dni)
    fijar(gestor, d, TipoDocumento.objects.create(nombre="Ajeno"))
    assert not Documento.objects.get().tipo_corregido


# --- Corregir campos


def corregir(gestor, d, version=None, **campos):
    """campos: clave=(mostrado, enviado)"""
    d.refresh_from_db()
    datos = {"version": str(d.analisis or "") if version is None else version}
    for clave, (mostrado, enviado) in campos.items():
        datos |= {f"mostrado-{clave}": mostrado, f"campo-{clave}": enviado}
    return gestor.post(f"/documentos/{d.pk}/campos/", datos, follow=True).content.decode()


def valor(d, clave="nif"):
    return next(x for x in revision.datos(Documento.objects.get(pk=d.pk)) if x.clave == clave)


def test_corregir_conserva_el_original(extraido, gestor):
    r = corregir(gestor, extraido, nif=("12345678Z", "00000000-t"))
    assert "Correcciones guardadas" in r and "Extraído: 12345678Z" in r
    x = valor(extraido)
    assert (x.valor, x.extraido.valor, x.problema) == ("00000000T", "12345678Z", "")
    assert x.correccion.usuario.username == "gestor"
    assert "(corregido)" in gestor.get(DETALLE).content.decode()


def test_rellenar_un_campo_no_encontrado(extraido, gestor):
    corregir(gestor, extraido, caducidad=("", "2 de enero de 2030"))
    assert valor(extraido, "caducidad").valor == "2030-01-02"


def test_vaciar_un_valor(extraido, gestor):
    corregir(gestor, extraido, nif=("12345678Z", "  "))
    assert valor(extraido).valor == "" and valor(extraido).extraido.valor == "12345678Z"


def test_valor_incorrecto_se_admite_con_aviso(extraido, gestor):
    """El documento puede tener de verdad un dato incorrecto."""
    r = corregir(gestor, extraido, nif=("12345678Z", "12345678A"))
    assert valor(extraido).valor == "12345678A" and "control no es correcto" in r


def test_sin_cambios(extraido, gestor):
    r = corregir(gestor, extraido, nif=("12345678Z", "12345678Z"))
    assert "No había cambios que guardar" in r
    assert not CorreccionValor.objects.exists()
    assert not Documento.objects.get().tipo_corregido


def test_deshacer(extraido, gestor):
    corregir(gestor, extraido, nif=("12345678Z", "00000000T"))
    datos = {
        "version": str(extraido.analisis), "mostrado-nif": "00000000T", "campo-nif": "x",
        "deshacer-nif": "on",
    }  # fmt: skip
    gestor.post(f"/documentos/{extraido.pk}/campos/", datos)
    assert valor(extraido).valor == "12345678Z" and not CorreccionValor.objects.exists()


def test_no_pisa_lo_que_otra_persona_corrige(extraido, gestor):
    """Dos gestores abren la página a la vez y cambian campos distintos."""
    corregir(gestor, extraido, nif=("12345678Z", "00000000T"))
    corregir(gestor, extraido, nif=("12345678Z", "12345678Z"), caducidad=("", "01/01/2030"))
    assert valor(extraido).valor == "00000000T"
    assert valor(extraido, "caducidad").valor == "2030-01-01"


def test_rechaza_si_se_ha_vuelto_a_analizar(extraido, gestor):
    r = corregir(gestor, extraido, version=str(uuid.uuid4()), nif=("12345678Z", "00000000T"))
    assert "analizado de nuevo" in r and not CorreccionValor.objects.exists()


def test_las_correcciones_sobreviven_al_reproceso(
    config,
    servidor,
    extraido,
    dni,
    gestor,
):
    corregir(gestor, extraido, nif=("12345678Z", "00000000T"))
    # El modelo ahora diría otra cosa: ni reclasifica ni oculta lo corregido.
    responder(servidor, clasificacion("otro"), {"nif": CITA_NIF, "caducidad": CITA_FECHA})
    gestor.post(f"/documentos/{extraido.pk}/analizar/")
    assert valor(extraido).valor == "00000000T"
    analizar_documento(extraido.pk)
    assert valor(extraido).valor == "00000000T"
    assert valor(extraido).extraido.valor == "12345678Z"
    assert valor(extraido, "caducidad").valor == "2030-02-01"
    assert Documento.objects.get().tipo_efectivo == dni


def test_cambiar_de_tipo_no_mezcla_campos(extraido, dni, padron, gestor):
    corregir(gestor, extraido, nif=("12345678Z", "00000000T"))
    fijar(gestor, extraido, padron)
    assert valor(extraido).valor == ""
    Documento.objects.update(estado="analizado")
    fijar(gestor, extraido, dni)
    assert valor(extraido).valor == "00000000T"


def test_campos_desconocidos_se_ignoran(extraido, gestor):
    assert "No había cambios que guardar" in corregir(gestor, extraido, inventado=("", "x"))
    assert not CorreccionValor.objects.exists()


def test_sin_tipo_no_se_corrigen_campos(crear, dni, gestor):
    assert "Indica primero el tipo" in corregir(gestor, crear(None), nif=("", "x"))


def test_caracteres_no_admitidos_y_longitud(extraido, gestor):
    CampoDocumento.objects.filter(clave="nif").update(tipo="texto")
    ValorExtraido.objects.update(tipo="texto")
    corregir(gestor, extraido, nif=("12345678Z", "a\0b" + "c" * 5000))
    assert valor(extraido).valor.startswith("abc") and len(valor(extraido).valor) == 2000


@pytest.mark.parametrize("accion", ["tipo", "campos", "analizar"])
@pytest.mark.parametrize("estado", ["pendiente", "analizando"])
def test_nada_se_toca_durante_el_analisis(extraido, dni, gestor, accion, estado):
    Documento.objects.update(estado=estado)
    datos = {
        "tipo": "", "version": str(extraido.analisis), "mostrado-nif": "", "campo-nif": "00000000T"
    }  # fmt: skip
    r = gestor.post(f"/documentos/{extraido.pk}/{accion}/", datos, follow=True)
    assert "se está analizando. Espera" in r.content.decode()
    d = Documento.objects.get()
    assert (d.estado, d.tipo_corregido) == (estado, False)
    assert not CorreccionValor.objects.exists() and not ProcrastinateJob.objects.exists()


def test_un_tipo_con_correcciones_no_se_borra(extraido, dni, gestor, crear_usuario):
    corregir(gestor, extraido, nif=("12345678Z", "00000000T"))
    DocumentoEsperado.objects.all().delete()
    gestor.force_login(crear_usuario("jefa", "admin"), "cuentas.backends.LocalBackend")
    r = gestor.post(f"/admin/documentos/{dni.pk}/borrar/", follow=True)
    assert "No se puede borrar" in r.content.decode()
    assert CorreccionValor.objects.exists()


def test_todo_se_muestra_escapado(extraido, gestor):
    CampoDocumento.objects.filter(clave="nif").update(tipo="texto")
    ValorExtraido.objects.update(tipo="texto", cita="<script>a</script>")
    r = corregir(gestor, extraido, nif=("12345678Z", '"><script>b</script>'))
    assert "<script>a" not in r and "<script>b" not in r
    assert "<script>b" not in gestor.get(DETALLE).content.decode()


# --- Reproceso de la solicitud


def test_analizar_todo(envio, crear, dni, gestor):
    crear(dni), crear(None, estado="error"), crear(dni, estado="analizando")
    r = gestor.post(DETALLE + "analizar/", follow=True)
    assert "analizar 2 documentos" in r.content.decode()
    assert sorted(Documento.objects.values_list("estado", flat=True)) == [
        "analizando", "pendiente", "pendiente",
    ]  # fmt: skip
    assert ProcrastinateJob.objects.count() == 2
    assert Solicitud.objects.get().estado == "procesando"


def test_analizar_todo_solo_la_ultima_version(envio, crear, dni, gestor):
    crear(dni)
    envio.solicitud.envios.create(
        version=2,
        nombre_original="y.zip",
        sha256="a" * 64,
        usuario=envio.usuario,
        sustituye=True,
    )
    gestor.post(DETALLE + "analizar/")
    assert Documento.objects.get().estado == "analizado"


# --- Visor


@pytest.fixture
def con_pdf(datos, crear):
    def con_pdf(contenido, paginas, **otros):
        d = crear(None)
        datos.mkdir(exist_ok=True)
        (datos / "fichero").write_bytes(contenido)
        Fichero.objects.filter(pk=d.fichero_id).update(
            **{"archivo": "fichero", "num_paginas": paginas} | otros
        )
        return d

    return con_pdf


def test_imagen_de_pagina(con_pdf, gestor):
    d = con_pdf(pdfs.pdf(pdfs.textual, pdfs.escaneada), 2)
    for n in (1, 2):
        r = gestor.get(f"/ficheros/{d.fichero_id}/paginas/{n}/")
        assert r.status_code == 200 and r["Content-Type"] == "image/png"
        assert r.content.startswith(b"\x89PNG")
        assert "no-store" in r["Cache-Control"] and r["X-Content-Type-Options"] == "nosniff"
    for n in (0, 3, 999999999):
        assert gestor.get(f"/ficheros/{d.fichero_id}/paginas/{n}/").status_code == 404


def test_imagen_de_un_pdf_ilegible(con_pdf, gestor):
    d = con_pdf(b"%PDF-1.4 x", 1)
    r = gestor.get(f"/ficheros/{d.fichero_id}/paginas/1/")
    assert r.status_code == 422 and "dañado" in r.content.decode()


def test_imagen_de_pagina_gigante(con_pdf, gestor):
    d = con_pdf(pdfs.pagina_gigante(), 1)
    assert gestor.get(f"/ficheros/{d.fichero_id}/paginas/1/").status_code == 200


def test_descargar_el_original(con_pdf, gestor):
    contenido = pdfs.pdf(pdfs.textual)
    d = con_pdf(contenido, 1, ruta_original='car/Año "x".pdf')
    r = gestor.get(f"/ficheros/{d.fichero_id}/pdf/")
    assert b"".join(r.streaming_content) == contenido
    assert (
        r["Content-Disposition"].startswith("attachment")
        and "car" not in (r["Content-Disposition"])
    )
    assert "no-store" in r["Cache-Control"]


def test_no_se_descarga_lo_que_no_es_pdf(con_pdf, gestor):
    d = con_pdf(b"<html>", None, estado="no_procesado")
    assert gestor.get(f"/ficheros/{d.fichero_id}/pdf/").status_code == 404


def rutas_de(d):
    f = d.fichero_id
    return [
        ("get", f"/ficheros/{f}/pdf/"), ("get", f"/ficheros/{f}/paginas/1/"),
        ("get", f"/documentos/{d.pk}/"), ("post", f"/documentos/{d.pk}/tipo/"),
        ("post", f"/documentos/{d.pk}/campos/"), ("post", f"/documentos/{d.pk}/analizar/"),
        ("post", DETALLE + "analizar/"), ("get", DETALLE),
    ]  # fmt: skip


def test_lo_no_visible_no_se_sirve(con_pdf, gestor, monkeypatch):
    d = con_pdf(pdfs.pdf(pdfs.textual), 1)
    monkeypatch.setattr(SolicitudQuerySet, "visibles_para", lambda self, u: self.none())
    for metodo, ruta in rutas_de(d):
        assert getattr(gestor, metodo)(ruta).status_code == 404, ruta


@pytest.mark.parametrize("rol", [None, ""])
def test_sin_rol_no_se_sirve(con_pdf, client, crear_usuario, rol):
    d = con_pdf(pdfs.pdf(pdfs.textual), 1)
    if rol is not None:
        u = crear_usuario("u", rol, guid_ad=uuid.uuid4())
        client.force_login(u, "cuentas.backends.ADBackend")
    for metodo, ruta in rutas_de(d):
        assert getattr(client, metodo)(ruta).status_code == (302 if rol is None else 403), ruta


def test_extraer_sin_texto_no_llama(dni):
    assert analisis.extraer_tipo([(1, "  ")], dni, None) == []


def test_revision_sin_envios(tipo, gestor):
    Solicitud.objects.create(numero="2026-001234-000001")
    assert gestor.get(DETALLE).status_code == 200
    assert gestor.post(DETALLE + "analizar/").status_code == 302


def test_numero_de_paginas_desfasado(con_pdf, gestor):
    d = con_pdf(pdfs.pdf(pdfs.textual), 5)
    assert gestor.get(f"/ficheros/{d.fichero_id}/paginas/4/").status_code == 422
