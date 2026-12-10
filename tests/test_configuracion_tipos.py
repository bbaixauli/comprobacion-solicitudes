import pytest
from django.db import IntegrityError, connection, transaction

from configuracion.models import (
    CampoDocumento,
    DocumentoEsperado,
    LimitesSubida,
    TipoDocumento,
    TipoExpediente,
)
from solicitudes.models import Solicitud

pytestmark = pytest.mark.django_db


def filas(*lista, iniciales=0):
    datos = {"filas-TOTAL_FORMS": len(lista), "filas-INITIAL_FORMS": iniciales}
    for i, fila in enumerate(lista):
        datos |= {f"filas-{i}-{k}": v for k, v in fila.items()}
    return datos


def datos_expediente(**cambios):
    return {
        "codigo": "000001",
        "nombre": "Beca",
        "prompt_informe": "Resume",
        "activo": "on",
        "conservacion": "defecto",
    } | cambios


def campo(clave="nif", **cambios):
    return {"clave": clave, "etiqueta": "NIF", "tipo": "nif", "orden": 0} | cambios


@pytest.fixture
def dni(db):
    return TipoDocumento.objects.create(nombre="DNI", descripcion="Identidad")


@pytest.fixture
def esperado(tipo, dni):
    return DocumentoEsperado.objects.create(
        tipo_expediente=tipo, tipo_documento=dni, obligatorio=True, descripcion="vigente", orden=5
    )


# --- Un tipo completo, de principio a fin


def test_definir_un_tipo_completo(admin):
    r = admin.post(
        "/admin/documentos/nuevo/",
        {"nombre": "DNI"} | filas(campo(), campo("caducidad", tipo="fecha")),
        follow=True,
    )
    assert "Cambios guardados" in r.content.decode()
    dni = TipoDocumento.objects.get()
    assert [c.clave for c in dni.campos.all()] == ["nif", "caducidad"]
    r = admin.post(
        "/admin/expedientes/nuevo/",
        datos_expediente() | filas({"tipo_documento": dni.pk, "obligatorio": "on", "orden": 1}),
        follow=True,
    )
    assert "Cambios guardados" in r.content.decode()
    t = TipoExpediente.objects.get()
    assert (t.codigo, t.prompt_informe, t.activo) == ("000001", "Resume", True)
    assert t.esperados.get().obligatorio
    assert "Beca" in admin.get("/admin/expedientes/").content.decode()


def test_editar_anadir_y_quitar_filas(admin, tipo, esperado):
    otro = TipoDocumento.objects.create(nombre="Padrón")
    datos = datos_expediente(nombre="Nuevo") | filas(
        {
            "id": esperado.pk,
            "tipo_documento": esperado.tipo_documento_id,
            "orden": 1,
            "DELETE": "on",
        },
        {"tipo_documento": otro.pk, "orden": 2},
        iniciales=1,
    )
    admin.post(f"/admin/expedientes/{tipo.pk}/", datos)
    e = tipo.esperados.get()
    assert (e.tipo_documento, e.obligatorio) == (otro, False)


def test_no_se_puede_editar_una_fila_de_otro_expediente(admin, tipo, esperado):
    ajeno = TipoExpediente.objects.create(codigo="000009", nombre="Ajeno")
    datos = datos_expediente() | filas(
        {
            "id": esperado.pk,
            "tipo_documento": esperado.tipo_documento_id,
            "orden": 1,
            "DELETE": "on",
        },
        iniciales=1,
    )
    admin.post(f"/admin/expedientes/{ajeno.pk}/", datos)
    assert tipo.esperados.count() == 1


def test_el_codigo_no_cambia_al_editar(admin, tipo):
    admin.post(f"/admin/expedientes/{tipo.pk}/", datos_expediente(codigo="999999") | filas())
    tipo.refresh_from_db()
    assert (tipo.codigo, tipo.nombre) == ("001234", "Beca")


# --- Valores no válidos


@pytest.mark.parametrize(
    "codigo", ["", "123", "1234567", "URB-01", "ÑAB_01", "٠٠٠٠٠١", "00 001", "001234", "urb 01"]
)
def test_codigo_invalido_o_repetido(admin, tipo, codigo):
    r = admin.post("/admin/expedientes/nuevo/", datos_expediente(codigo=codigo) | filas())
    assert r.status_code == 200 and "errorlist" in r.content.decode()
    assert TipoExpediente.objects.count() == 1


@pytest.mark.parametrize("codigo", ["abc", "123", "URB-01", "ÑAB_01", "urb 01", "ÁBC_01"])
def test_codigo_invalido_en_base_de_datos(codigo):
    with pytest.raises(IntegrityError):
        TipoExpediente.objects.create(codigo=codigo, nombre="x")


@pytest.mark.parametrize("nombre", ["", "dni", " DNI ", "otro", "Otro", " OTRO "])
def test_nombre_de_documento_invalido_o_repetido(admin, dni, nombre):
    r = admin.post("/admin/documentos/nuevo/", {"nombre": nombre} | filas())
    assert "errorlist" in r.content.decode()
    assert TipoDocumento.objects.count() == 1


@pytest.mark.parametrize("clave", ["", "Nif", "1nif", "con espacio", "año", "a-b", "x\n y"])
def test_clave_de_campo_invalida(admin, clave):
    r = admin.post("/admin/documentos/nuevo/", {"nombre": "DNI"} | filas(campo(clave)))
    assert "errorlist" in r.content.decode()
    # Se guarda todo o nada.
    assert not TipoDocumento.objects.exists()


def test_claves_de_campo_repetidas(admin):
    r = admin.post("/admin/documentos/nuevo/", {"nombre": "DNI"} | filas(campo(), campo()))
    assert "errorlist" in r.content.decode()
    assert not TipoDocumento.objects.exists()


def test_tipo_de_campo_desconocido(admin):
    admin.post("/admin/documentos/nuevo/", {"nombre": "DNI"} | filas(campo(tipo="raro")))
    assert not CampoDocumento.objects.exists()


def test_documento_esperado_repetido(admin, dni):
    fila = {"tipo_documento": dni.pk, "orden": 1}
    r = admin.post("/admin/expedientes/nuevo/", datos_expediente() | filas(fila, fila))
    assert "errorlist" in r.content.decode()
    assert not TipoExpediente.objects.exists()


def test_error_al_editar_no_cambia_el_titulo(admin, tipo):
    r = admin.post(f"/admin/expedientes/{tipo.pk}/", datos_expediente() | filas({"orden": -1}))
    assert "errorlist" in r.content.decode()
    assert "<h1>001234 — Ayuda</h1>" in r.content.decode()


def test_el_contenido_se_muestra_escapado(admin):
    TipoExpediente.objects.create(codigo="000002", nombre="<script>alert(1)</script>")
    assert "<script>alert" not in admin.get("/admin/expedientes/").content.decode()


# --- Clonado


def test_clonar(admin, tipo, esperado):
    admin.post(f"/admin/expedientes/{tipo.pk}/clonar/", {"codigo": "000002", "nombre": "Copia"})
    copia = TipoExpediente.objects.get(codigo="000002")
    assert not copia.activo
    assert copia.prompt_informe == "Hola"
    e = copia.esperados.get()
    assert (e.tipo_documento, e.obligatorio, e.descripcion, e.orden) == (
        esperado.tipo_documento, True, "vigente", 5,
    )  # fmt: skip


def test_la_copia_es_independiente_del_original(tipo, esperado):
    copia = tipo.clonar("000002", "Copia")
    copia.esperados.all().delete()
    copia.prompt_informe = "otro"
    copia.save()
    tipo.refresh_from_db()
    assert tipo.esperados.get() == esperado
    assert tipo.prompt_informe == "Hola" and tipo.activo


def test_clonar_con_codigo_existente(admin, tipo):
    r = admin.post(f"/admin/expedientes/{tipo.pk}/clonar/", {"codigo": "001234", "nombre": "x"})
    assert "errorlist" in r.content.decode()
    assert TipoExpediente.objects.count() == 1


# --- Borrado


def test_borrar_expediente_sin_uso(admin, tipo, esperado):
    assert admin.get(f"/admin/expedientes/{tipo.pk}/borrar/").status_code == 200
    assert TipoExpediente.objects.exists()
    admin.post(f"/admin/expedientes/{tipo.pk}/borrar/")
    assert not TipoExpediente.objects.exists()
    assert TipoDocumento.objects.exists()


def test_no_se_borra_un_expediente_con_solicitudes(admin, tipo):
    Solicitud.objects.create(numero="2026-001234-000001")
    r = admin.post(f"/admin/expedientes/{tipo.pk}/borrar/", follow=True)
    assert "No se puede borrar" in r.content.decode()
    assert TipoExpediente.objects.exists()


def test_no_se_borra_un_documento_en_uso(admin, dni, esperado):
    r = admin.post(f"/admin/documentos/{dni.pk}/borrar/", follow=True)
    assert "No se puede borrar" in r.content.decode()
    assert TipoDocumento.objects.exists()


def test_borrar_documento_sin_uso_borra_sus_campos(admin, dni):
    CampoDocumento.objects.create(tipo_documento=dni, clave="nif", etiqueta="NIF")
    admin.post(f"/admin/documentos/{dni.pk}/borrar/")
    assert not CampoDocumento.objects.exists()


# --- Borrado de varios


def test_borrar_varios_pide_confirmacion(admin, tipo):
    otro = TipoExpediente.objects.create(codigo="000002", nombre="Otro")
    r = admin.get("/admin/expedientes/borrar/", {"id": [tipo.pk, otro.pk]})
    assert r.status_code == 200
    assert "Borrar 2 tipos de expediente" in r.content.decode()
    assert TipoExpediente.objects.count() == 2


def test_borrar_varios_expedientes_borra_los_que_puede(admin, tipo, esperado):
    otro = TipoExpediente.objects.create(codigo="000002", nombre="Otro")
    usado = TipoExpediente.objects.create(codigo="000003", nombre="Con solicitudes")
    Solicitud.objects.create(numero="2026-000003-000001")
    r = admin.post("/admin/expedientes/borrar/", {"id": [tipo.pk, otro.pk, usado.pk]}, follow=True)
    html = r.content.decode()
    assert "Tipos borrados: 2" in html
    assert "No se han borrado 1" in html and "Con solicitudes" in html
    assert list(TipoExpediente.objects.all()) == [usado]
    assert TipoDocumento.objects.exists()


def test_borrar_varios_documentos_borra_los_que_puede(admin, dni, esperado):
    libre = TipoDocumento.objects.create(nombre="Libre")
    CampoDocumento.objects.create(tipo_documento=libre, clave="nif", etiqueta="NIF")
    r = admin.post("/admin/documentos/borrar/", {"id": [dni.pk, libre.pk]}, follow=True)
    html = r.content.decode()
    assert "Tipos borrados: 1" in html and "No se han borrado 1" in html
    assert list(TipoDocumento.objects.all()) == [dni]
    assert not CampoDocumento.objects.exists()


def test_borrar_varios_audita_cada_uno(admin, tipo):
    from auditoria.models import Evento

    otro = TipoExpediente.objects.create(codigo="000002", nombre="Otro")
    admin.post("/admin/expedientes/borrar/", {"id": [tipo.pk, otro.pk]})
    eventos = Evento.objects.filter(accion="borrar tipo de expediente")
    assert sorted(eventos.values_list("objeto", flat=True)) == sorted(
        [f"expediente_borrar/{tipo.pk}", f"expediente_borrar/{otro.pk}"]
    )
    assert {e.nombre for e in eventos} == {"emergencia"}
    assert {e.detalle for e in eventos} == {str(tipo), str(otro)}


@pytest.mark.parametrize(
    "ids", [[], ["abc"], ["-1"], ["99999"], ["99999999999999999999999"], ["١"]]
)
def test_borrar_varios_sin_seleccion_valida(admin, tipo, ids):
    for metodo in (admin.get, admin.post):
        r = metodo("/admin/expedientes/borrar/", {"id": ids}, follow=True)
        assert "Marca al menos un tipo para borrarlo." in r.content.decode()
    assert TipoExpediente.objects.exists()


def test_borrar_varios_ignora_ids_repetidos_o_invalidos(admin, tipo):
    r = admin.post("/admin/expedientes/borrar/", {"id": [tipo.pk, tipo.pk, "x"]}, follow=True)
    assert "Tipos borrados: 1" in r.content.decode()
    assert not TipoExpediente.objects.exists()


def test_el_listado_permite_seleccionar(admin, tipo, dni):
    html = admin.get("/admin/expedientes/").content.decode()
    assert f'name="id" value="{tipo.pk}"' in html and "Borrar los seleccionados" in html
    html = admin.get("/admin/documentos/").content.decode()
    assert f'name="id" value="{dni.pk}"' in html and "Borrar los seleccionados" in html


# --- Límites


def limites(**cambios):
    return {
        "max_zip_mb": 10, "max_descomprimido_mb": 50, "max_ficheros": 5, "max_paginas": 20
    } | cambios  # fmt: skip


def test_limites(admin):
    assert LimitesSubida.actual().max_zip_mb == 200
    admin.post("/admin/limites/", limites())
    assert LimitesSubida.actual().max_zip_mb == 10
    admin.post("/admin/limites/", limites(max_zip_mb=11))
    assert LimitesSubida.objects.get().max_zip_mb == 11


@pytest.mark.parametrize(
    "cambio", [{"max_zip_mb": 0}, {"max_zip_mb": -1}, {"max_ficheros": ""}, {"max_zip_mb": 51},
               {"max_paginas": 10001}]
)  # fmt: skip
def test_limites_invalidos(admin, cambio):
    r = admin.post("/admin/limites/", limites(**cambio))
    assert "errorlist" in r.content.decode()
    assert not LimitesSubida.objects.exists()


# --- Migración de solicitudes anteriores


@pytest.mark.django_db(transaction=True)
def test_migracion_conserva_solicitudes_anteriores():
    from django.db.migrations.executor import MigrationExecutor

    try:
        e = MigrationExecutor(connection)
        e.migrate([("solicitudes", "0001_initial"), ("configuracion", "0001_initial")])
        vieja = e.loader.project_state([("solicitudes", "0001_initial")]).apps
        for n in ("2026-000007-000001", "2026-000007-000002", "2025-000008-000001"):
            vieja.get_model("solicitudes", "Solicitud").objects.create(numero=n)
    finally:
        e = MigrationExecutor(connection)
        e.migrate(e.loader.graph.leaf_nodes())
    assert set(Solicitud.objects.values_list("numero", "tipo_id")) == {
        ("2026-000007-000001", "000007"),
        ("2026-000007-000002", "000007"),
        ("2025-000008-000001", "000008"),
    }
    assert not TipoExpediente.objects.filter(activo=True).exists()


def test_borrado_en_base_de_datos_protegido(tipo):
    Solicitud.objects.create(numero="2026-001234-000001")
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as c:
        c.execute("DELETE FROM configuracion_tipoexpediente")
        connection.check_constraints()
