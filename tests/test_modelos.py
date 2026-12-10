import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from configuracion.models import TipoExpediente
from solicitudes.models import Documento, Envio, Fichero, Solicitud, ruta_envio, ruta_fichero

pytestmark = pytest.mark.django_db
SHA = "a" * 64


@pytest.fixture
def usuario():
    return get_user_model().objects.create_user("gestor", rol="gestor")


@pytest.fixture
def solicitud(tipo):
    return Solicitud.objects.create(numero="2026-001234-000056")


@pytest.fixture
def envio(solicitud, usuario):
    return Envio.objects.create(
        solicitud=solicitud,
        version=1,
        nombre_original="x.zip",
        archivo="x",
        sha256=SHA,
        usuario=usuario,
    )


@pytest.fixture
def fichero(envio):
    return Fichero.objects.create(envio=envio, ruta_original="a.pdf", archivo="a", sha256=SHA)


def test_partes_del_numero(solicitud):
    solicitud.refresh_from_db()
    partes = (solicitud.anyo, solicitud.tipo_id, solicitud.secuencial)
    assert partes == ("2026", "001234", "000056")


def test_numero_unico(solicitud):
    with pytest.raises(IntegrityError):
        Solicitud.objects.create(numero=solicitud.numero)


INVALIDOS = [
    "",
    "2026-1234-000056",
    "2026-00123a-000056",  # el código del tipo, en mayúsculas
    "2026-001-34-000056",
    "2026-ÑRB_01-000056",
    "2026_001234_000056",
    "26-001234-000056",
    "2026-001234-00005",
    "x026-001234-000056",
    "٢٠٢٦-001234-000056",
]


@pytest.mark.parametrize("numero", INVALIDOS)
def test_numero_invalido_rechazado_en_base_de_datos(numero):
    with pytest.raises(IntegrityError):
        Solicitud.objects.create(numero=numero)


@pytest.mark.parametrize("numero", [*INVALIDOS, "2026-001234-000056\n"])
def test_numero_invalido_rechazado_en_validacion(numero):
    with pytest.raises(ValidationError):
        Solicitud(numero=numero).full_clean()


def test_tipo_no_configurado_rechazado(tipo):
    from django.db import connection

    with pytest.raises(IntegrityError):
        Solicitud.objects.create(numero="2026-999999-000001")
        connection.check_constraints()


def test_el_tipo_se_obtiene_del_numero(tipo):
    otro = TipoExpediente.objects.create(codigo="000002", nombre="Otro tipo")
    assert Solicitud.objects.create(numero="2026-000002-000001").tipo == otro


def test_tipo_distinto_del_numero_rechazado(tipo):
    TipoExpediente.objects.create(codigo="000002", nombre="Otro tipo")
    with pytest.raises(IntegrityError):
        Solicitud.objects.create(numero="2026-001234-000001", tipo_id="000002")


def test_visibles_para(solicitud, usuario):
    assert list(Solicitud.objects.visibles_para(usuario)) == [solicitud]
    assert not Solicitud.objects.visibles_para(AnonymousUser()).exists()
    usuario.rol = ""
    assert not Solicitud.objects.visibles_para(usuario).exists()
    usuario.rol, usuario.is_active = "admin", False
    assert not Solicitud.objects.visibles_para(usuario).exists()


def test_visibles_para_respeta_filtros_previos(solicitud, usuario):
    assert not Solicitud.objects.filter(anyo="1999").visibles_para(usuario).exists()


def nuevo_envio(envio, **cambios):
    datos = dict(
        solicitud=envio.solicitud,
        version=2,
        nombre_original="x.zip",
        archivo="x",
        sha256=SHA,
        usuario=envio.usuario,
    )
    return Envio.objects.create(**(datos | cambios))


def test_varias_versiones_conservan_las_anteriores(envio):
    nuevo_envio(envio)
    assert [e.version for e in envio.solicitud.envios.all()] == [2, 1]


@pytest.mark.parametrize("cambios", [{"version": 1}, {"version": 0}, {"sha256": "no"}])
def test_envio_invalido(envio, cambios):
    with pytest.raises(IntegrityError):
        nuevo_envio(envio, **cambios)


def test_ruta_de_fichero_unica_por_envio(fichero):
    with pytest.raises(IntegrityError):
        Fichero.objects.create(envio=fichero.envio, ruta_original="a.pdf", archivo="b", sha256=SHA)


def test_varios_documentos_por_fichero(fichero):
    Documento.objects.create(fichero=fichero, pagina_inicio=1, pagina_fin=2)
    Documento.objects.create(fichero=fichero, pagina_inicio=3, pagina_fin=3)
    assert fichero.documentos.count() == 2


def test_documento_sin_rango_es_el_fichero_entero(fichero):
    assert str(Documento.objects.create(fichero=fichero)) == "a.pdf"


@pytest.mark.parametrize(("inicio", "fin"), [(0, 1), (3, 2), (1, None), (None, 1)])
def test_rango_invalido(fichero, inicio, fin):
    with pytest.raises(IntegrityError):
        Documento.objects.create(fichero=fichero, pagina_inicio=inicio, pagina_fin=fin)


@pytest.mark.parametrize("ruta", [ruta_envio, ruta_fichero])
def test_la_ruta_en_disco_no_usa_el_nombre_recibido(ruta):
    assert "passwd" not in ruta(None, "../../etc/passwd")
