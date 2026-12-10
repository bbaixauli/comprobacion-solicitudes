"""Código del tipo de expediente: seis caracteres, letras sin acentos ni Ñ, cifras y _.

Distingue mayúsculas y minúsculas: URB_01 y urb_01 pueden ser procedimientos distintos.
"""

import io

import openpyxl
import pytest

from configuracion import excel
from configuracion.models import TipoExpediente
from solicitudes.contraste import sin_respaldo
from solicitudes.ingesta import ErrorIngesta, ingestar_zip, numero_expediente
from solicitudes.models import Solicitud

from .test_configuracion_tipos import datos_expediente, filas
from .test_ingesta import hacer_zip

pytestmark = pytest.mark.django_db


@pytest.fixture
def urbanismo(db):
    return TipoExpediente.objects.create(codigo="URB_01", nombre="Licencia de obras")


@pytest.mark.parametrize(
    ("nombre", "numero"),
    [
        ("2026-URB_01-000001.zip", "2026-URB_01-000001"),
        ("2026-urb_01-000001_subsanacion.zip", "2026-urb_01-000001"),
        ("carpeta/2026-Ab_C12-000123.ZIP", "2026-Ab_C12-000123"),
        ("2026-001234-000001.zip", "2026-001234-000001"),
    ],
)
def test_numero_del_nombre(nombre, numero):
    assert numero_expediente(nombre) == numero


@pytest.mark.parametrize(
    "nombre",
    ["2026-URB-01-000001.zip", "2026-URB_1-000001.zip", "2026-ÑRB_01-000001.zip",
     "2026-ÁRB_01-000001.zip", "2026-URB_01-00001.zip", "2026-URB_01-0000012.zip",
     "2026-URB_01-000001.pdf"],
)  # fmt: skip
def test_nombres_no_validos(nombre):
    with pytest.raises(ErrorIngesta):
        numero_expediente(nombre)


def test_mayusculas_y_minusculas_son_tipos_distintos(urbanismo, crear_usuario):
    otro = TipoExpediente.objects.create(codigo="urb_01", nombre="Otro procedimiento")
    usuario = crear_usuario("ana", "gestor")
    ingestar_zip(hacer_zip(), "2026-urb_01-000007.zip", usuario)
    ingestar_zip(hacer_zip(), "2026-URB_01-000007.zip", usuario)
    assert {(s.numero, s.tipo) for s in Solicitud.objects.all()} == {
        ("2026-urb_01-000007", otro),
        ("2026-URB_01-000007", urbanismo),
    }


def test_sin_tipo_con_esas_mayusculas_no_se_admite(urbanismo, crear_usuario):
    with pytest.raises(ErrorIngesta, match="urb_01 no está configurado"):
        ingestar_zip(hacer_zip(), "2026-urb_01-000001.zip", crear_usuario("ana", "gestor"))


def test_pantallas(admin, urbanismo, crear_usuario):
    r = admin.post(
        "/admin/expedientes/nuevo/", datos_expediente(codigo="itE_02") | filas(), follow=True
    )
    assert r.status_code == 200 and TipoExpediente.objects.filter(codigo="itE_02").exists()
    admin.post(f"/admin/expedientes/{urbanismo.pk}/clonar/", {"codigo": "urb_01", "nombre": "x"})
    assert set(TipoExpediente.objects.values_list("codigo", flat=True)) == {
        "URB_01", "urb_01", "itE_02"
    }  # fmt: skip
    r = admin.post("/admin/expedientes/nuevo/", datos_expediente(codigo="ÑRB_01") | filas())
    assert "errorlist" in r.content.decode()
    ingestar_zip(hacer_zip(), "2026-URB_01-000001.zip", crear_usuario("ana", "gestor"))
    r = admin.get("/", {"numero": "urb_01"})  # la búsqueda no distingue mayúsculas
    assert [s.numero for s in r.context["listado"]] == ["2026-URB_01-000001"]


def test_excel_conserva_mayusculas(urbanismo):
    hc = openpyxl.load_workbook(io.BytesIO(excel.exportar(None)))
    hc[excel.EXPEDIENTES].append(["urb_01", "Otro", "", "", "", "", "Sí"])
    hc[excel.ESPERADOS].append(["URB_01", "DNI", "Sí", "", ""])
    hc[excel.DOCUMENTOS].append(["DNI", "", "No", ""])
    salida = io.BytesIO()
    hc.save(salida)
    excel.importar(salida)
    assert TipoExpediente.objects.get(codigo="urb_01").nombre == "Otro"
    assert urbanismo.esperados.get().tipo_documento.nombre == "DNI"
    assert not TipoExpediente.objects.get(codigo="urb_01").esperados.exists()


def test_el_numero_de_expediente_no_es_un_dato_sin_respaldo():
    fuente = "Expediente: 2026-URB_01-000001"
    assert sin_respaldo("Expediente 2026-URB_01-000001: falta el DNI.", fuente) == []
    assert sin_respaldo("Expediente 2026-urb_01-000001.", fuente) == [
        "expediente 2026-urb_01-000001"
    ]
