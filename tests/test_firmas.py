"""Comprobación básica de firmas electrónicas en PDF, niveles N1–N3 (#48)."""

import datetime
import io

import pytest
from asn1crypto import keys
from asn1crypto import x509 as ax509
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID, ObjectIdentifier
from django.core.management import call_command
from pyhanko.pdf_utils.generic import NameObject, TextStringObject
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.sign import signers

from solicitudes import firmas, informes, ocr
from solicitudes.models import Documento, Fichero
from solicitudes.tasks import comprobar_firmas

from . import pdfs

UTC = datetime.UTC
INICIO = datetime.datetime(2025, 1, 1, tzinfo=UTC)
ORGANIZACION_ID = ObjectIdentifier("2.5.4.97")
EMPLEADO = "2.16.724.1.3.5.7.2"
SELLO = "2.16.724.1.3.5.6.2"
_CLAVE_CA = ec.generate_private_key(ec.SECP256R1())
_CA = (
    x509.CertificateBuilder()
    .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "AC de pruebas")]))
    .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "AC de pruebas")]))
    .public_key(_CLAVE_CA.public_key())
    .serial_number(1)
    .not_valid_before(INICIO)
    .not_valid_after(INICIO + datetime.timedelta(days=3650))
    .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
    .sign(_CLAVE_CA, hashes.SHA256())
)
ANA = {
    NameOID.COMMON_NAME: "GARCIA LOPEZ ANA - 12345678Z",
    NameOID.SERIAL_NUMBER: "IDCES-12345678Z",
    NameOID.GIVEN_NAME: "ANA",
    NameOID.SURNAME: "GARCIA LOPEZ",
}


def certificado(sujeto, politicas=(), dias=3650):
    clave = ec.generate_private_key(ec.SECP256R1())
    b = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(o, v) for o, v in sujeto.items()]))
        .issuer_name(_CA.subject)
        .public_key(clave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(INICIO)
        .not_valid_after(INICIO + datetime.timedelta(days=dias))
        .add_extension(
            x509.KeyUsage(True, True, False, False, False, False, False, False, False),
            critical=True,
        )
    )
    if politicas:
        b = b.add_extension(
            x509.CertificatePolicies(
                [x509.PolicyInformation(ObjectIdentifier(p), None) for p in politicas]
            ),
            critical=False,
        )
    cert = b.sign(_CLAVE_CA, hashes.SHA256())
    return cert, clave


def _asn1(cert):
    return ax509.Certificate.load(cert.public_bytes(serialization.Encoding.DER))


def firmar(datos, sujeto=ANA, campo="Firma1", **opciones):
    cert, clave = certificado(sujeto, **opciones)
    firmante = signers.SimpleSigner(
        signing_cert=_asn1(cert),
        signing_key=keys.PrivateKeyInfo.load(
            clave.private_bytes(
                serialization.Encoding.DER,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        ),
        cert_registry=None,
    )
    salida = signers.sign_pdf(
        IncrementalPdfFileWriter(io.BytesIO(datos)),
        signers.PdfSignatureMetadata(field_name=campo),
        signer=firmante,
    )
    return salida.getvalue()


@pytest.fixture
def analizar(tmp_path):
    """Las firmas, comprobadas en el subproceso como en producción."""

    def analizar(datos):
        ruta = tmp_path / "f.pdf"
        ruta.write_bytes(datos)
        return ocr.firmas(ruta)

    return analizar


PDF = pdfs.pdf(pdfs.textual)


# --- Firmante, a partir del certificado


@pytest.mark.parametrize(
    ("sujeto", "politicas", "esperado"),
    [
        (ANA, (), ("ANA GARCIA LOPEZ", "12345678Z", "persona", "")),
        (
            {NameOID.COMMON_NAME: "PEREZ RUIZ LUIS - 87654321X"},
            (),
            ("PEREZ RUIZ LUIS", "", "", ""),
        ),
        (
            ANA | {NameOID.ORGANIZATION_NAME: "AYUNTAMIENTO DE EJEMPLO"},
            (EMPLEADO,),
            ("ANA GARCIA LOPEZ", "12345678Z", "empleado_publico", "AYUNTAMIENTO DE EJEMPLO"),
        ),
        (
            {
                NameOID.COMMON_NAME: "SELLO AYUNTAMIENTO",
                NameOID.ORGANIZATION_NAME: "AYUNTAMIENTO DE EJEMPLO",
                ORGANIZACION_ID: "VATES-P4700000E",
            },
            (SELLO,),
            ("AYUNTAMIENTO DE EJEMPLO", "P4700000E", "sello", ""),
        ),
        (
            ANA
            | {NameOID.ORGANIZATION_NAME: "CONSTRUCCIONES SL", ORGANIZACION_ID: "VATES-B12345674"},
            (),
            ("ANA GARCIA LOPEZ", "12345678Z", "representante", "CONSTRUCCIONES SL"),
        ),
        ({NameOID.COMMON_NAME: "ALGO"}, (), ("ALGO", "", "", "")),
    ],
)
def test_firmante(sujeto, politicas, esperado):
    cert, _ = certificado(sujeto, politicas)
    f = firmas.firmante(_asn1(cert))
    assert (f["firmante"], f["nif"], f["tipo"], f["entidad"]) == esperado


# --- Comprobación en el subproceso


def test_sin_firma(analizar):
    assert analizar(PDF) == []


def test_firma_integra(analizar):
    [f] = analizar(firmar(PDF))
    assert f["integra"] and f["cubre_todo"] and f["modificacion"] == "NONE"
    assert (f["firmante"], f["nif"], f["tipo"]) == ("ANA GARCIA LOPEZ", "12345678Z", "persona")
    assert f["emisor"] == "AC de pruebas" and f["campo"] == "Firma1"
    assert f["certificado_vigente"] and not f["sello_tiempo"]
    assert datetime.datetime.fromisoformat(f["fecha"]).year >= 2026


def test_documento_alterado(analizar):
    datos = bytearray(firmar(PDF))
    datos[datos.index(b"Lorem") if b"Lorem" in datos else 12] ^= 0x01  # dentro de lo firmado
    [f] = analizar(bytes(datos))
    assert not f.get("integra") or f.get("error")


def test_cambio_despues_de_firmar(analizar):
    escritor = IncrementalPdfFileWriter(io.BytesIO(firmar(PDF)))
    escritor.root[NameObject("/Lang")] = TextStringObject("es")
    escritor.update_root()
    salida = io.BytesIO()
    escritor.write(salida)
    [f] = analizar(salida.getvalue())
    assert f["integra"] and not f["cubre_todo"] and f["modificacion"] == "OTHER"
    assert firmas.describir(f)["avisos"] == [
        "Después de firmar se hicieron cambios: otros cambios en el contenido"
    ]


def test_dos_firmas(analizar):
    otro = {NameOID.COMMON_NAME: "LUIS", NameOID.SERIAL_NUMBER: "87654321X"}
    primera, segunda = analizar(firmar(firmar(PDF), otro, campo="Firma2"))
    assert primera["integra"] and not primera["cubre_todo"]
    assert primera["modificacion"] == "FORM_FILLING" and firmas.describir(primera)["avisos"] == []
    assert segunda["cubre_todo"] and segunda["nif"] == "87654321X"


def test_certificado_caducado(analizar):
    [f] = analizar(firmar(PDF, dias=30))
    assert f["integra"] and not f["certificado_vigente"]
    assert "no estaba vigente" in firmas.describir(f)["avisos"][0]


def test_firma_dañada(analizar):
    """Una firma ilegible hace ilegibles las del fichero: se avisa y se procesa igual."""
    datos = bytearray(firmar(PDF))
    inicio = datos.index(b"/Contents <") + len(b"/Contents <")
    datos[inicio : inicio + 200] = b"0" * 200
    with pytest.raises(ocr.ErrorLectura, match="No se han podido leer las firmas"):
        analizar(bytes(datos))


def test_descripcion_de_una_firma_que_no_se_puede_comprobar():
    f = {"campo": "Firma1", "error": "La firma está dañada o no se puede comprobar"}
    assert firmas.describir(f)["avisos"] == [f["error"]]


@pytest.mark.parametrize("datos", [b"%PDF-1.4 basura", b"no es un pdf", b""])
def test_pdf_ilegible(analizar, datos):
    with pytest.raises(ocr.ErrorLectura, match="No se han podido leer las firmas"):
        analizar(datos)


# --- En la aplicación


@pytest.fixture
def fichero_firmado(crear_fichero, datos, dni):
    f = crear_fichero(estado="procesado", num_paginas=1, formato="pdf")
    datos.mkdir(exist_ok=True)
    (datos / f.archivo.name).write_bytes(firmar(PDF))
    return f


@pytest.mark.django_db
def test_se_comprueba_al_procesar_y_con_el_comando(fichero_firmado):
    comprobar_firmas(fichero_firmado)
    assert fichero_firmado.firmas[0]["nif"] == "12345678Z"
    otro = Fichero.objects.create(
        envio=fichero_firmado.envio, ruta_original="b.jpg", archivo="b", sha256="b" * 64,
        estado="procesado", formato="jpeg",
    )  # fmt: skip
    comprobar_firmas(otro)
    assert otro.firmas is None and otro.firmas_error == ""
    salida = io.StringIO()
    call_command("comprobar_firmas", stdout=salida)
    assert "PDF comprobados: 1; con firma electrónica: 1" in salida.getvalue()
    fichero_firmado.refresh_from_db()
    assert fichero_firmado.firmas[0]["integra"]
    call_command("comprobar_firmas", stdout=(salida := io.StringIO()))
    assert "PDF comprobados: 0" in salida.getvalue()
    call_command("comprobar_firmas", "--todos", stdout=(salida := io.StringIO()))
    assert "PDF comprobados: 1" in salida.getvalue()


@pytest.mark.django_db
def test_pdf_ilegible_no_impide_procesar(crear_fichero, datos):
    f = crear_fichero(estado="procesado", num_paginas=1, formato="pdf")
    datos.mkdir(exist_ok=True)
    (datos / f.archivo.name).write_bytes(b"%PDF-1.4 basura")
    comprobar_firmas(f)
    assert f.firmas is None and "No se han podido leer las firmas" in f.firmas_error


@pytest.fixture
def documento(fichero_firmado, dni):
    comprobar_firmas(fichero_firmado)
    fichero_firmado.save()
    return Documento.objects.create(
        fichero=fichero_firmado, tipo=dni, tipo_nombre="DNI", estado="analizado"
    )


@pytest.mark.django_db
def test_pantalla_del_documento(documento, gestor):
    html = gestor.get(f"/documentos/{documento.pk}/").content.decode()
    assert "<h2>Firma electrónica</h2>" in html
    assert "Firmado por ANA GARCIA LOPEZ (NIF 12345678Z)" in html
    assert "persona física" in html and "íntegra; cubre todo el documento" in html
    assert "no si el certificado es de un prestador de confianza" in html
    Fichero.objects.filter(pk=documento.fichero_id).update(firmas=[])
    html = gestor.get(f"/documentos/{documento.pk}/").content.decode()
    assert "No tiene firma electrónica. Si está firmado, la firma es escaneada." in html
    Fichero.objects.filter(pk=documento.fichero_id).update(firmas=None, firmas_error="Raro")
    assert (
        "No se ha podido comprobar: Raro"
        in gestor.get(f"/documentos/{documento.pk}/").content.decode()
    )


@pytest.mark.django_db
def test_en_el_informe(documento):
    from solicitudes.models import ValorExtraido

    ValorExtraido.objects.create(
        documento=documento, clave="nif", etiqueta="Nif", tipo="nif", literal="12345678Z",
        valor="12345678Z", pagina=1, valido=True,
    )  # fmt: skip
    datos = informes.instantanea(documento.fichero.envio)
    [d] = datos["esperados"][0]["documentos"]
    assert d["firmas"][0]["nif"] == "12345678Z"
    texto = informes.variables(datos, "marca")["documentos"]
    linea = next(x for x in texto.splitlines() if "Firma electrónica" in x)
    assert "Firmado por ANA GARCIA LOPEZ (NIF 12345678Z); persona física" in linea
    assert "confianza no verificada; el NIF coincide con «Nif»" in linea
    ValorExtraido.objects.filter(documento=documento).update(valor="00000000T")
    texto = informes.variables(informes.instantanea(documento.fichero.envio), "m")["documentos"]
    assert "el NIF no coincide con ningún NIF extraído del documento" in texto


@pytest.mark.django_db
def test_sin_comprobar_no_cambia_la_instantanea(crear_fichero, dni):
    f = crear_fichero(estado="procesado", num_paginas=1, formato="pdf")
    Documento.objects.create(fichero=f, tipo=dni, tipo_nombre="DNI", estado="analizado")
    [d] = informes.instantanea(f.envio)["esperados"][0]["documentos"]
    assert "firmas" not in d
    Fichero.objects.filter(pk=f.pk).update(firmas=[])
    [d] = informes.instantanea(f.envio)["esperados"][0]["documentos"]
    texto = informes.variables(informes.instantanea(f.envio), "m")["documentos"]
    assert d["firmas"] == [] and "Firma electrónica: no tiene" in texto
