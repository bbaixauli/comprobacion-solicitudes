"""Formatos de fecha, hora y número del manual de estilos (#40)."""

import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from django.template import Context, Template

from config import formato
from solicitudes.validadores import VALIDADORES

from .test_revision import corregir, crear, envio, extraido, valor  # noqa: F401

NBSP = "\N{NO-BREAK SPACE}"
UTC = datetime.UTC


@pytest.mark.parametrize(
    ("valor", "decimales", "esperado"),
    [
        (0, None, "0"), (999, None, "999"), (1234, None, "1234"), (9999, None, "9999"),
        (10000, None, "10.000"), (1234567, None, "1.234.567"), (-12345, None, "-12.345"),
        (Decimal("1234.5"), None, "1234,5"), (Decimal("12345.678"), 2, "12.345,68"),
        (2.5, 0, "3"), (-2.5, 0, "-3"), (0.1, None, "0,1"), ("1250.00", None, "1250,00"),
        (Decimal("-0.001"), 2, "0,00"), (1e20, 0, "100.000.000.000.000.000.000"),
        (None, None, ""), ("", None, ""), ("abc", None, "abc"), (float("nan"), None, "nan"),
    ],
)  # fmt: skip
def test_numero(valor, decimales, esperado):
    assert formato.numero(valor, decimales) == esperado


@pytest.mark.parametrize(
    ("valor", "esperado"),
    [(1250, "1.250,00"), ("999.5", "999,50"), (Decimal("1234567.891"), "1.234.567,89"),
     (-80, "-80,00"), (0, "0,00")],
)  # fmt: skip
def test_moneda(valor, esperado):
    assert formato.moneda(valor) == f"{esperado}{NBSP}€"


def test_moneda_y_porcentaje_de_lo_que_no_es_numero():
    assert formato.moneda(None) == formato.porcentaje(None) == ""
    assert formato.moneda("x") == "x" and formato.porcentaje("x") == "x"


def test_porcentaje():
    assert formato.porcentaje(21) == f"21{NBSP}%"
    assert formato.porcentaje(Decimal("33.333"), 1) == f"33,3{NBSP}%"
    assert formato.porcentaje(10000) == f"10.000{NBSP}%"


def test_fechas_y_horas_en_hora_de_madrid():
    # 23:30 en UTC del 18 de noviembre son las 00:30 del 19 en Madrid.
    momento = datetime.datetime(2026, 11, 18, 23, 30, 5, tzinfo=UTC)
    assert formato.fecha(momento) == "19/11/2026"
    assert formato.fecha_larga(momento) == "19 de noviembre de 2026"
    assert formato.hora(momento) == "00:30"
    assert formato.hora(momento, segundos=True) == "00:30:05"
    assert formato.fecha_hora(momento) == "19/11/2026 00:30"
    assert formato.fecha_hora(momento, True) == "19/11/2026 00:30:05"
    verano = datetime.datetime(2026, 7, 1, 7, 5, tzinfo=UTC)
    assert formato.hora(verano) == "09:05"


def test_fechas_sin_hora_y_valores_raros():
    dia = datetime.date(2026, 1, 5)
    assert formato.fecha(dia) == "05/01/2026" and formato.fecha_hora(dia) == "05/01/2026"
    assert formato.fecha_larga(dia) == "5 de enero de 2026"
    assert formato.hora(datetime.time(14, 7)) == "14:07"
    assert formato.fecha(None) == formato.fecha_larga(None) == formato.hora(None) == ""
    assert formato.fecha("ayer") == "ayer"
    otra_zona = datetime.datetime(2026, 1, 5, 23, 0, tzinfo=ZoneInfo("America/New_York"))
    assert formato.fecha_hora(otra_zona) == "06/01/2026 05:00"


@pytest.mark.parametrize(
    ("valor", "tipo", "esperado"),
    [
        ("2026-11-19", "fecha", "19/11/2026"),
        ("2026-02-30", "fecha", "2026-02-30"),  # no existe: se muestra tal cual
        ("19 nov", "fecha", "19 nov"),  # dato con problema, sin forma canónica
        ("1250.00", "importe", f"1.250,00{NBSP}€"),
        ("12345.5", "numero", "12.345,5"),
        ("1234", "numero", "1234"),
        ("1.234,5", "numero", "1.234,5"),
        ("2026-11-19", "texto", "2026-11-19"),
        ("12345678Z", "nif", "12345678Z"),
        ("", "importe", ""),
    ],
)
def test_dato(valor, tipo, esperado):
    assert formato.dato(valor, tipo) == esperado


@pytest.mark.parametrize(
    ("canonico", "tipo"),
    [("2026-11-19", "fecha"), ("1250.00", "importe"), ("-80.00", "importe"),
     ("12345.5", "numero"), ("1234", "numero"), ("0.25", "numero")],
)  # fmt: skip
def test_lo_mostrado_se_vuelve_a_entender(canonico, tipo):
    """Si el gestor guarda lo que ve, el validador recupera el mismo valor."""
    assert VALIDADORES[tipo](formato.dato(canonico, tipo)) == canonico


def test_filtros_en_plantillas(settings):
    momento = datetime.datetime(2026, 11, 19, 8, 5, 9, tzinfo=UTC)
    html = Template(
        "{{ m|fecha }}|{{ m|fecha_larga }}|{{ m|hora }}|{{ m|fecha_hora }}|"
        '{{ m|fecha_hora:"segundos" }}|{{ n|numero }}|{{ n|numero:2 }}|{{ i|moneda }}|'
        '{{ p|porcentaje }}|{{ v|dato:"importe" }}|{{ m }}|{{ x|floatformat:2 }}'
    ).render(Context({"m": momento, "n": 12345, "i": 1250, "p": 21, "v": "3.5", "x": 1234.5}))
    assert html.split("|") == [
        "19/11/2026", "19 de noviembre de 2026", "09:05", "19/11/2026 09:05",
        "19/11/2026 09:05:09", "12.345", "12.345,00", f"1.250,00{NBSP}€", f"21{NBSP}%",
        f"3,50{NBSP}€", "19/11/2026 09:05", "1234,50",
    ]  # fmt: skip


def test_los_identificadores_no_llevan_puntos():
    """Sin USE_THOUSAND_SEPARATOR: un pk en una URL o un formulario no se toca."""
    assert Template("{{ n }}").render(Context({"n": 123456})) == "123456"


# --- Datos extraídos e informes


@pytest.fixture
def con_datos(extraido):  # noqa: F811
    from configuracion.models import CampoDocumento
    from solicitudes.models import ValorExtraido

    CampoDocumento.objects.create(
        tipo_documento=extraido.tipo, clave="tasa", etiqueta="Tasa", tipo="importe", orden=5
    )
    for clave, tipo, canonico in (
        ("caducidad", "fecha", "2030-01-02"),
        ("tasa", "importe", "1250.00"),
    ):
        ValorExtraido.objects.create(
            documento=extraido, clave=clave, etiqueta=clave.title(), tipo=tipo, literal=canonico,
            valor=canonico, pagina=1, valido=True,
        )  # fmt: skip
    return extraido


@pytest.mark.django_db
def test_el_gestor_ve_y_corrige_con_formato_espanol(con_datos, gestor):
    html = gestor.get(f"/documentos/{con_datos.pk}/").content.decode()
    for texto in ("02/01/2030", f"1.250,00{NBSP}€"):
        assert f'name="mostrado-{"caducidad" if "/" in texto else "tasa"}" value="{texto}"' in html
    assert html.count('value="02/01/2030"') == 2
    # Enviar lo que se ve no es una corrección; cambiarlo sí, y se guarda en forma canónica.
    corregir(gestor, con_datos, caducidad=("02/01/2030", "02/01/2030"))
    assert valor(con_datos, "caducidad").correccion is None
    r = corregir(gestor, con_datos, tasa=(f"1.250,00{NBSP}€", "1.300,5 €"))
    assert valor(con_datos, "tasa").valor == "1300.50"
    assert f"Extraído: 1.250,00{NBSP}€" in r
    detalle = gestor.get("/solicitudes/2026-001234-000001/").content.decode()
    assert "02/01/2030" in detalle and f"1.300,50{NBSP}€" in detalle


@pytest.mark.django_db
def test_el_informe_recibe_los_datos_con_formato(con_datos):
    from solicitudes import informes

    datos = informes.instantanea(con_datos.fichero.envio)
    texto = informes.variables(datos, "marca")["documentos"]
    # El texto se pasa a una línea: el espacio irrompible queda como espacio normal.
    assert "Caducidad: 02/01/2030" in texto and "Tasa: 1.250,00 €" in texto
    # El texto que repite esos datos no se marca como sin respaldo.
    mensaje = informes.variables(datos, "marca")["informacion"]
    from solicitudes.contraste import sin_respaldo

    assert sin_respaldo("Caduca el 2 de enero de 2030; tasa de 1.250,00 €.", mensaje) == []


@pytest.mark.django_db
def test_un_informe_anterior_no_pasa_a_desactualizado(con_datos, gestor):
    """Los informes guardados antes de #40 no tienen «tipo_dato» en su instantánea."""
    from solicitudes import informes
    from solicitudes.models import Informe

    e = con_datos.fichero.envio
    datos = informes.instantanea(e)
    antiguos = informes._comparable(datos)
    i = Informe.objects.create(
        solicitud=e.solicitud, envio=e, version=1, usuario=gestor_usuario(), datos=antiguos
    )
    assert not informes.desactualizado(i)
    assert "tipo_dato" in str(datos) and "tipo_dato" not in str(antiguos)


def gestor_usuario():
    from django.contrib.auth import get_user_model

    return get_user_model().objects.get(username="gestor")
