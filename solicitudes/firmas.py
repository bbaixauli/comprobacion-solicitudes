"""Firmas electrónicas de un PDF (PAdES): comprobación básica, sin validar la confianza (#48).

Se ejecuta en el subproceso de `extraccion.py`, sin Django: el PDF no es confiable.

Por cada firma se comprueba (niveles N1–N3):
- N1: que hay una firma electrónica, no una firma escaneada.
- N2: que la firma es íntegra y válida criptográficamente, si cubre todo el documento y qué se
  modificó después de firmar.
- N3: quién firmó (nombre, NIF y tipo de certificado), quién emitió el certificado y la fecha.

No se comprueba si el prestador es de confianza ni si el certificado estaba revocado (N4–N5):
para eso está @firma. La fecha es la que declara quien firma, salvo que haya sello de tiempo.
"""

import io
import logging
import re

from .validadores import ValorInvalido, nif

# Perfiles de certificados de las Administraciones públicas (OID 2.16.724.1.3.5.*).
EMPLEADO_PUBLICO = "2.16.724.1.3.5.7."
SELLO_ORGANO = "2.16.724.1.3.5.6."
TIPOS = {
    "persona": "persona física",
    "empleado_publico": "certificado de empleado público",
    "sello": "sello electrónico de órgano",
    "representante": "representante de una entidad",
    "entidad": "entidad",
    "": "no identificado",
}
# Modificaciones después de firmar. Añadir otra firma o rellenar un formulario es lo normal en un
# documento con varias firmas; lo demás puede alterar lo que se ve.
MODIFICACIONES = {
    "NONE": "ninguna",
    "LTA_UPDATES": "solo datos de validación",
    "FORM_FILLING": "otras firmas o campos de formulario",
    "ANNOTATIONS": "anotaciones",
    "OTHER": "otros cambios en el contenido",
}
_PREFIJO = re.compile(r"\A(?:IDC|PAS|VAT|NTR|TIN)[A-Z]{2}-")
_NIF_EN_NOMBRE = re.compile(r"\s*-\s*(?:NIF:?\s*)?[0-9A-Z]\d{7}[0-9A-Z]\b.*\Z", re.I)


def _nif(valor):
    if not valor:
        return ""
    try:
        return nif(_PREFIJO.sub("", str(valor).strip().upper()))
    except ValorInvalido:
        return ""


def _politicas(certificado):
    try:
        politicas = certificado.certificate_policies_value
    except (ValueError, KeyError):
        return []
    return [p["policy_identifier"].dotted for p in politicas or []]


def firmante(certificado):
    """Nombre, NIF y tipo de quien firma, según su certificado."""
    sujeto = certificado.subject.native
    politicas = _politicas(certificado)
    persona = (
        " ".join(str(sujeto[c]).strip() for c in ("given_name", "surname") if sujeto.get(c))
        or _NIF_EN_NOMBRE.sub("", str(sujeto.get("common_name", ""))).strip()
    )
    entidad = str(sujeto.get("organization_name", "")).strip()
    nif_persona = _nif(sujeto.get("serial_number"))
    nif_entidad = _nif(sujeto.get("organization_identifier"))
    if any(p.startswith(SELLO_ORGANO) for p in politicas):
        tipo = "sello"
    elif any(p.startswith(EMPLEADO_PUBLICO) for p in politicas):
        tipo = "empleado_publico"
    elif nif_entidad and (sujeto.get("given_name") or nif_persona):
        tipo = "representante"
    elif nif_entidad:
        tipo = "entidad"
    elif nif_persona or sujeto.get("given_name") or sujeto.get("surname"):
        tipo = "persona"
    else:
        tipo = ""
    nombre = entidad if tipo in ("sello", "entidad") and entidad else persona or entidad
    return {
        "firmante": nombre[:200],
        "nif": nif_entidad if tipo in ("sello", "entidad") else nif_persona or nif_entidad,
        "tipo": tipo,
        "entidad": entidad[:200] if tipo in ("representante", "empleado_publico") else "",
    }


def _emisor(certificado):
    emisor = certificado.issuer.native
    return str(emisor.get("common_name") or emisor.get("organization_name") or "")[:200]


def _fecha(valor):
    return valor.isoformat() if valor else None


def _una(firma, contexto):
    from pyhanko.sign.validation import validate_pdf_signature

    resultado = {"campo": str(firma.field_name or "")[:200]}
    estado = validate_pdf_signature(firma, signer_validation_context=contexto)
    certificado = estado.signing_cert
    sello = estado.timestamp_validity
    # Con sello de tiempo válido, su fecha; si no, la que declara quien firma.
    con_sello = bool(sello and sello.intact and sello.valid)
    momento = sello.timestamp if con_sello else estado.signer_reported_dt
    validez = certificado["tbs_certificate"]["validity"]
    desde, hasta = validez["not_before"].native, validez["not_after"].native
    modificacion = estado.modification_level.name if estado.modification_level else "OTHER"
    resultado |= firmante(certificado) | {
        "emisor": _emisor(certificado),
        "fecha": _fecha(momento),
        "sello_tiempo": con_sello,
        "integra": bool(estado.intact and estado.valid),
        "cubre_todo": estado.coverage.name == "ENTIRE_FILE",
        "modificacion": modificacion if modificacion in MODIFICACIONES else "OTHER",
        "certificado_vigente": bool(momento and desde <= momento <= hasta),
        "error": "",
    }
    return resultado


def analizar(ruta):
    """Lista de firmas del PDF, en el orden en que se hicieron."""
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko_certvalidator import ValidationContext

    # Sin autoridades de confianza ni conexión: la confianza no se valida aquí, y pyHanko
    # registraría como error no poder construir la cadena del certificado.
    logging.disable(logging.CRITICAL)
    contexto = ValidationContext(trust_roots=[], allow_fetching=False)
    with open(ruta, "rb") as f:
        lector = PdfFileReader(io.BytesIO(f.read()), strict=False)
        firmas = []
        for firma in lector.embedded_signatures:
            try:
                firmas.append(_una(firma, contexto))
            except Exception:  # noqa: BLE001 — una firma rota no impide ver las demás
                firmas.append(
                    {
                        "campo": str(firma.field_name or "")[:200],
                        "error": "La firma está dañada o no se puede comprobar",
                    }
                )
        return firmas


# --- Presentación (proceso web)


def describir(firma):
    """Frases para la pantalla y el informe: qué consta y qué conviene revisar."""
    import datetime

    from config import formato

    if firma.get("error"):
        return {"titulo": "Firma electrónica que no se puede comprobar", "datos": [],
                "avisos": [firma["error"]]}  # fmt: skip
    nombre = firma["firmante"] or "firmante no identificado"
    titulo = f"Firmado por {nombre}" + (f" (NIF {firma['nif']})" if firma["nif"] else "")
    datos = [TIPOS.get(firma["tipo"], TIPOS[""])]
    if firma.get("entidad"):
        datos.append(firma["entidad"])
    if firma["fecha"]:
        momento = datetime.datetime.fromisoformat(firma["fecha"])
        origen = "con sello de tiempo" if firma["sello_tiempo"] else "fecha que declara quien firma"
        datos.append(f"el {formato.fecha_hora(momento)} ({origen})")
    if firma["emisor"]:
        datos.append(f"certificado emitido por {firma['emisor']}")
    avisos = []
    if not firma["integra"]:
        avisos.append("La firma no es válida: el documento se ha alterado o la firma está dañada")
    elif firma["cubre_todo"]:
        datos.append("íntegra; cubre todo el documento")
    else:
        cambio = MODIFICACIONES.get(firma["modificacion"], MODIFICACIONES["OTHER"])
        if firma["modificacion"] == "NONE":
            datos.append("íntegra")
        elif firma["modificacion"] in ("LTA_UPDATES", "FORM_FILLING"):
            datos.append(f"íntegra; después de firmar se añadieron {cambio}")
        else:
            avisos.append(f"Después de firmar se hicieron cambios: {cambio}")
    if firma["integra"] and not firma["certificado_vigente"]:
        avisos.append("El certificado no estaba vigente en la fecha de la firma")
    _afirma(firma.get("afirma"), datos, avisos)
    return {"titulo": titulo, "datos": datos, "avisos": avisos}


def _afirma(resultado, datos, avisos):
    """Lo que dice @firma de la confianza y la revocación (#54). Un rechazo es una alerta."""
    if not resultado:
        return
    mensaje = resultado.get("mensaje", "")
    estado = resultado.get("estado")
    if estado == "valida":
        datos.append("validada con @firma: prestador de confianza y certificado no revocado")
    elif estado == "no_valida":
        avisos.append(f"@firma no la considera válida: {mensaje}")
    elif estado == "indeterminada":
        avisos.append(f"@firma no ha podido determinar si es válida: {mensaje}")
    elif estado == "pendiente":
        datos.append("pendiente de validar con @firma")
    else:
        avisos.append(f"No se ha podido validar con @firma: {mensaje}")


def en_una_linea(firma):
    """Para el prompt del informe: una línea con lo que consta."""
    d = describir(firma)
    verificada = (firma.get("afirma") or {}).get("estado") in ("valida", "no_valida")
    confianza = [] if verificada else ["confianza no verificada"]
    return "; ".join([d["titulo"], *d["datos"], *d["avisos"], *confianza])


# --- Para validar con @firma (#54): solo la firma y la huella de lo firmado, no el documento

MAX_CMS = 1024 * 1024
ALGORITMOS = {
    "sha1": "http://www.w3.org/2000/09/xmldsig#sha1",
    "sha256": "http://www.w3.org/2001/04/xmlenc#sha256",
    "sha384": "http://www.w3.org/2001/04/xmldsig-more#sha384",
    "sha512": "http://www.w3.org/2001/04/xmlenc#sha512",
}


def para_validar(ruta):
    """Por cada firma: su CMS y la huella de los bytes que firma, en base64."""
    import base64

    from pyhanko.pdf_utils.reader import PdfFileReader

    logging.disable(logging.CRITICAL)
    with open(ruta, "rb") as f:
        lector = PdfFileReader(io.BytesIO(f.read()), strict=False)
        resultado = []
        for firma in lector.embedded_signatures:
            elemento = {"campo": str(firma.field_name or "")[:200]}
            try:
                cms = bytes(firma.pkcs7_content)
                algoritmo = firma.md_algorithm
                if len(cms) > MAX_CMS or algoritmo not in ALGORITMOS:
                    raise ValueError(algoritmo)
                elemento |= {
                    "cms": base64.b64encode(cms).decode(),
                    "algoritmo": ALGORITMOS[algoritmo],
                    "huella": base64.b64encode(firma.compute_digest()).decode(),
                }
            except Exception:  # noqa: BLE001 — una firma rota no impide validar las demás
                elemento["error"] = "La firma está dañada o usa un algoritmo no admitido"
            resultado.append(elemento)
        return resultado
