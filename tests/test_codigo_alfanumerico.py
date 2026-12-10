"""Código del tipo de expediente alfanumérico: letras, cifras y _ (por ejemplo URB_01)."""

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
        ("2026-urb_01-000001_subsanacion.zip", "2026-URB_01-000001"),
        ("carpeta/2026-Ab_C12-000123.ZIP", "2026-AB_C12-000123"),
        ("2026-001234-000001.zip", "2026-001234-000001"),
    ],
)
def test_numero_del_nombre(nombre, numero):
    assert numero_expediente(nombre) == numero


@pytest.mark.parametrize(
    "nombre",
    ["2026-URB-01-000001.zip", "2026-URB_1-000001.zip", "2026-ÑRB_01-000001.zip",
     "2026-URB_01-00001.zip", "2026-URB_01-0000012.zip", "2026-URB_01-000001.pdf"],
)  # fmt: skip
def test_nombres_no_validos(nombre):
    with pytest.raises(ErrorIngesta):
        numero_expediente(nombre)


def test_se_recibe_con_su_tipo(urbanismo, crear_usuario):
    envio = ingestar_zip(hacer_zip(), "2026-urb_01-000007.zip", crear_usuario("ana", "gestor"))
    s = Solicitud.objects.get()
    assert (s.numero, s.tipo) == ("2026-URB_01-000007", urbanismo)
    assert envio.solicitud == s


def test_pantallas(admin, urbanismo, crear_usuario):
    r = admin.post(
        "/admin/expedientes/nuevo/", datos_expediente(codigo="itE_02") | filas(), follow=True
    )
    assert r.status_code == 200 and TipoExpediente.objects.filter(codigo="ITE_02").exists()
    r = admin.post(
        f"/admin/expedientes/{urbanismo.pk}/clonar/", {"codigo": "urb_02", "nombre": "x"}
    )
    assert TipoExpediente.objects.filter(codigo="URB_02").exists()
    ingestar_zip(hacer_zip(), "2026-URB_01-000001.zip", crear_usuario("ana", "gestor"))
    r = admin.get("/", {"numero": "urb_01"})
    assert [s.numero for s in r.context["listado"]] == ["2026-URB_01-000001"]


def test_excel(urbanismo):
    hc = openpyxl.load_workbook(io.BytesIO(excel.exportar(None)))
    hc[excel.EXPEDIENTES].append(["ite_03", "ITE", "", "", "", "", "Sí"])
    hc[excel.ESPERADOS].append(["urb_01", "DNI", "Sí", "", ""])
    hc[excel.DOCUMENTOS].append(["DNI", "", "No", ""])
    salida = io.BytesIO()
    hc.save(salida)
    excel.importar(salida)
    assert TipoExpediente.objects.filter(codigo="ITE_03").exists()
    assert urbanismo.esperados.get().tipo_documento.nombre == "DNI"
    exportado = openpyxl.load_workbook(io.BytesIO(excel.exportar()))
    codigos = [f[0] for f in exportado[excel.EXPEDIENTES].iter_rows(min_row=2, values_only=True)]
    assert codigos == ["ITE_03", "URB_01"]


def test_el_numero_de_expediente_no_es_un_dato_sin_respaldo():
    texto = "Expediente 2026-URB_01-000001: falta el DNI."
    assert sin_respaldo(texto, "Expediente: 2026-URB_01-000001") == []
