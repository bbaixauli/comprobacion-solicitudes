import io
import zipfile

import openpyxl
import openpyxl.xml
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.forms.models import model_to_dict

from auditoria.models import Evento
from configuracion import excel
from configuracion.models import CampoDocumento, DocumentoEsperado, TipoDocumento, TipoExpediente

from .test_conservacion import antiguedad, solicitud  # noqa: F401 (fixture)

pytestmark = pytest.mark.django_db

CABECERAS = {hoja: [c.titulo for c in columnas] for hoja, columnas in excel.HOJAS.items()}


def libro(**hojas):
    """Un .xlsx con las hojas indicadas: {nombre_python: [filas]}. Cabeceras por defecto."""
    nombres = {
        "documentos": excel.DOCUMENTOS,
        "campos": excel.CAMPOS,
        "expedientes": excel.EXPEDIENTES,
        "esperados": excel.ESPERADOS,
    }
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for clave, filas in hojas.items():
        nombre = nombres.get(clave, clave)
        hoja = wb.create_sheet(nombre)
        if nombre in CABECERAS:
            hoja.append(CABECERAS[nombre])
        for fila in filas:
            hoja.append(fila)
    salida = io.BytesIO()
    wb.save(salida)
    salida.seek(0)
    return salida


def importar(fichero, confirmar=False):
    return excel.importar(fichero, confirmar)


def errores(fichero, confirmar=False):
    with pytest.raises(excel.ErrorImportacion) as e:
        excel.importar(fichero, confirmar)
    return [(x.hoja, x.fila, x.columna, x.mensaje) for x in e.value.errores]


def leer(contenido):
    wb = openpyxl.load_workbook(io.BytesIO(contenido))
    return {h: [list(f) for f in wb[h].iter_rows(values_only=True)] for h in wb.sheetnames}


def instantanea():
    return {
        "documentos": [model_to_dict(d, exclude="id") for d in TipoDocumento.objects.all()],
        "campos": sorted(
            (c.tipo_documento.nombre, c.clave, c.etiqueta, c.tipo, c.descripcion, c.orden)
            for c in CampoDocumento.objects.all()
        ),
        "expedientes": [model_to_dict(e, exclude="id") for e in TipoExpediente.objects.all()],
        "esperados": sorted(
            (
                e.tipo_expediente.codigo,
                e.tipo_documento.nombre,
                e.obligatorio,
                e.descripcion,
                e.orden,
            )
            for e in DocumentoEsperado.objects.all()
        ),  # fmt: skip
    }


@pytest.fixture
def configuracion(tipo):
    dni = TipoDocumento.objects.create(
        nombre="DNI", descripcion='=HYPERLINK("http://malo")', pregunta="¿Vigente?"
    )
    renta = TipoDocumento.objects.create(nombre="Renta", generar_resumen=True)
    CampoDocumento.objects.create(tipo_documento=dni, clave="nif", etiqueta="NIF", tipo="nif")
    CampoDocumento.objects.create(
        tipo_documento=dni, clave="caducidad", etiqueta="Caducidad", tipo="fecha", orden=20
    )
    tipo.descripcion = "Línea 1\nLínea 2"
    tipo.conservacion, tipo.conservacion_dias = "dias", 365
    tipo.save()
    TipoExpediente.objects.create(codigo="000002", nombre="Otra", activo=False)
    DocumentoEsperado.objects.create(tipo_expediente=tipo, tipo_documento=dni, orden=10)
    DocumentoEsperado.objects.create(
        tipo_expediente=tipo, tipo_documento=renta, obligatorio=False, descripcion="Último año"
    )
    return dni


# --- Exportación


def test_ida_y_vuelta(configuracion):
    antes = instantanea()
    contenido = excel.exportar()
    DocumentoEsperado.objects.all().delete()
    TipoExpediente.objects.all().delete()
    TipoDocumento.objects.all().delete()
    resumen = importar(io.BytesIO(contenido))
    assert instantanea() == antes
    assert resumen.creados == {
        excel.DOCUMENTOS: 2, excel.CAMPOS: 2, excel.EXPEDIENTES: 2, excel.ESPERADOS: 2
    }  # fmt: skip
    assert leer(excel.exportar()) == leer(contenido)


def test_importar_dos_veces_no_cambia_nada(configuracion):
    contenido = excel.exportar()
    resumen = importar(io.BytesIO(contenido))
    assert not resumen.creados and not resumen.actualizados
    assert resumen.sin_cambios[excel.CAMPOS] == 2
    assert "sin cambios" in str(resumen)


def test_un_texto_con_formula_se_exporta_como_texto(configuracion):
    wb = openpyxl.load_workbook(io.BytesIO(excel.exportar()))
    celda = wb[excel.DOCUMENTOS]["B2"]
    assert celda.value == '=HYPERLINK("http://malo")'
    assert celda.data_type == "s"


def test_el_codigo_se_exporta_como_texto(configuracion):
    wb = openpyxl.load_workbook(io.BytesIO(excel.exportar()))
    assert wb[excel.EXPEDIENTES]["A2"].value == "000002"
    assert wb[excel.EXPEDIENTES]["A2"].number_format == "@"
    assert wb[excel.ESPERADOS]["A2"].value == "001234"


def test_valores_legibles(configuracion):
    hojas = leer(excel.exportar())
    assert hojas[excel.CAMPOS][1] == ["DNI", "nif", "NIF", "NIF/NIE/CIF", None, 0]
    # Por código: 000002 va antes que 001234. Los esperados, por orden: Renta (0) y DNI (10).
    assert hojas[excel.EXPEDIENTES][1][4:] == ["Plazo por defecto", None, "No"]
    assert hojas[excel.EXPEDIENTES][2][4:] == ["Plazo propio", 365, "Sí"]
    assert hojas[excel.ESPERADOS][1][1:3] == ["Renta", "No"]


@pytest.mark.parametrize(
    ("tablas", "llenas"),
    [
        ("todo", set(excel.HOJAS)),
        ("documentos", {excel.DOCUMENTOS, excel.CAMPOS}),
        ("expedientes", {excel.EXPEDIENTES, excel.ESPERADOS}),
        (None, set()),
    ],
)
def test_exportar_por_tablas(configuracion, tablas, llenas):
    hojas = leer(excel.exportar(tablas))
    assert list(hojas) == [excel.INSTRUCCIONES, *excel.HOJAS]
    for hoja in excel.HOJAS:
        assert hojas[hoja][0] == CABECERAS[hoja]
        assert (len(hojas[hoja]) > 1) == (hoja in llenas), hoja


def test_texto_demasiado_largo_para_excel(admin, tipo):
    TipoExpediente.objects.filter(pk=tipo.pk).update(prompt_informe="x" * 40000)
    r = admin.get("/admin/excel/exportar/", follow=True)
    assert "supera los 32767 caracteres" in r.content.decode()


def test_vistas_de_descarga(admin, configuracion):
    r = admin.get("/admin/excel/exportar/", {"tablas": "documentos"})
    assert r["Content-Type"] == excel.TIPO_XLSX
    assert r["Content-Disposition"].startswith('attachment; filename="configuracion-documentos-')
    assert len(leer(r.content)[excel.CAMPOS]) == 3
    r = admin.get("/admin/excel/exportar/", {"tablas": "../x"})
    assert "configuracion-todo-" in r["Content-Disposition"]
    r = admin.get("/admin/excel/plantilla/")
    assert r["Content-Disposition"] == 'attachment; filename="plantilla-configuracion.xlsx"'
    assert all(len(f) == 1 for h, f in leer(r.content).items() if h != excel.INSTRUCCIONES)
    assert Evento.objects.filter(accion="exportar configuración").exists()


def test_los_listados_enlazan_el_excel(admin):
    for ruta, tablas in (
        ("/admin/expedientes/", "expedientes"),
        ("/admin/documentos/", "documentos"),
    ):
        html = admin.get(ruta).content.decode()
        assert f"/admin/excel/exportar/?tablas={tablas}" in html
        assert "/admin/excel/importar/" in html and "/admin/excel/plantilla/" in html


def test_la_plantilla_se_puede_importar_vacia(db):
    assert str(importar(io.BytesIO(excel.exportar(None)))) == "El fichero no tiene datos"


# --- Importación: añadir y actualizar


def test_crear_con_valores_por_defecto(db):
    importar(
        libro(
            documentos=[["DNI"]],
            campos=[["DNI", "nif", "NIF"], ["dni", "fecha", "Fecha", "fecha"]],
            expedientes=[["000001", "Beca"]],
            esperados=[["000001", "DNI"]],
        )
    )
    dni = TipoDocumento.objects.get()
    assert (dni.descripcion, dni.generar_resumen) == ("", False)
    assert [(c.clave, c.tipo, c.orden) for c in dni.campos.all()] == [
        ("nif", "texto", 10), ("fecha", "fecha", 20)
    ]  # fmt: skip
    beca = TipoExpediente.objects.get()
    assert (beca.activo, beca.conservacion, beca.prompt_informe) == (True, "defecto", "")
    esperado = DocumentoEsperado.objects.get()
    assert (esperado.obligatorio, esperado.orden) == (True, 10)


def test_actualizar_sin_borrar_ni_vaciar(configuracion, tipo):
    resumen = importar(
        libro(
            documentos=[["dni", None, None, "¿Caducado?"]],
            campos=[["DNI", "nif", "NIF del titular"], ["DNI", "nombre", "Nombre"]],
            expedientes=[[1234, "Ayuda nueva", None, None, "Plazo por defecto"]],
        )
    )
    dni = TipoDocumento.objects.get(pk=configuracion.pk)
    # Se reconoce sin mayúsculas, no se renombra y la celda vacía no borra la descripción.
    assert (dni.nombre, dni.pregunta) == ("DNI", "¿Caducado?")
    assert dni.descripcion.startswith("=HYPERLINK")
    assert [(c.clave, c.etiqueta, c.orden) for c in dni.campos.all()] == [
        ("nif", "NIF del titular", 0), ("caducidad", "Caducidad", 20), ("nombre", "Nombre", 30)
    ]  # fmt: skip
    tipo.refresh_from_db()
    assert (tipo.nombre, tipo.descripcion) == ("Ayuda nueva", "Línea 1\nLínea 2")
    assert (tipo.conservacion, tipo.conservacion_dias) == ("defecto", 365)
    assert tipo.esperados.count() == 2
    assert resumen.actualizados == {excel.DOCUMENTOS: 1, excel.CAMPOS: 1, excel.EXPEDIENTES: 1}
    assert resumen.creados == {excel.CAMPOS: 1}


def test_valores_alternativos(db):
    importar(
        libro(
            documentos=[["A", None, "si"], ["B", None, True], ["C", None, "NO"]],
            campos=[
                ["A", "x", "X", "nif/nie/cif", None, "5"],
                ["A", "y", "Y", "importe", None, 7.0],
            ],
            expedientes=[["000001", "E", None, None, "dias", 30, 0]],
        )
    )
    assert list(TipoDocumento.objects.values_list("generar_resumen", flat=True)) == [
        True, True, False
    ]  # fmt: skip
    assert list(CampoDocumento.objects.values_list("tipo", "orden")) == [("nif", 5), ("importe", 7)]
    e = TipoExpediente.objects.get()
    assert (e.conservacion, e.conservacion_dias, e.activo) == ("dias", 30, False)


def test_las_hojas_que_faltan_no_se_tocan(configuracion):
    antes = instantanea()
    importar(libro(documentos=[["Nuevo"]]))
    despues = instantanea()
    assert len(despues["documentos"]) == 3
    assert {k: v for k, v in despues.items() if k != "documentos"} == {
        k: v for k, v in antes.items() if k != "documentos"
    }


def test_se_ignoran_las_filas_vacias_y_las_instrucciones(db):
    fichero = libro(documentos=[[None, "  "], ["DNI"], [None]], Instrucciones=[["Hola"]])
    assert importar(fichero).creados == {excel.DOCUMENTOS: 1}


def test_referencias_a_lo_creado_en_el_mismo_fichero(db):
    importar(
        libro(
            documentos=[["Nuevo"]],
            campos=[["nuevo", "a", "A"]],
            expedientes=[["000009", "E"]],
            esperados=[["000009", "NUEVO"]],
        )
    )
    assert DocumentoEsperado.objects.get().tipo_documento.nombre == "Nuevo"


# --- Importación: errores


def test_se_muestran_todos_los_errores_y_no_se_guarda_nada(configuracion):
    antes = instantanea()
    resultado = errores(
        libro(
            documentos=[["Válido"], ["Otro"], ["X", None, "quizá"], ["válido"]],
            campos=[["DNI", "Mal", "Mal"], ["DNI", "ok", "Ok", "color"], ["Nada", "a", "A"]],
            expedientes=[["12", "Corto"], ["000005", "Variables", None, "Hola {{nada}}"]],
            esperados=[["000777", "DNI"], ["001234", "X"], [None, "DNI"]],
        )
    )
    assert instantanea() == antes
    assert not TipoDocumento.objects.filter(nombre="Válido").exists()
    hojas_filas = [(h, f, c) for h, f, c, _ in resultado]
    assert hojas_filas == [
        (excel.DOCUMENTOS, 3, "Nombre"),  # «otro» está reservado
        (excel.DOCUMENTOS, 4, "Generar resumen"),
        (excel.DOCUMENTOS, 5, ""),  # repetido sin distinguir mayúsculas
        (excel.CAMPOS, 2, "Clave"),
        (excel.CAMPOS, 3, "Tipo"),
        (excel.CAMPOS, 4, "Documento"),
        (excel.EXPEDIENTES, 2, "Código"),
        (excel.EXPEDIENTES, 3, "Prompt del informe"),
        (excel.ESPERADOS, 2, "Expediente"),
        (excel.ESPERADOS, 3, "Documento"),
        (excel.ESPERADOS, 4, "Expediente"),
    ]
    mensajes = dict(((h, f, c), m) for h, f, c, m in resultado)
    assert "fila 2" in mensajes[(excel.DOCUMENTOS, 5, "")]
    assert "Escribe Sí o No" in mensajes[(excel.DOCUMENTOS, 4, "Generar resumen")]
    assert "No existe «Nada»" in mensajes[(excel.CAMPOS, 4, "Documento")]
    assert "tiene errores en la hoja Documentos" in mensajes[(excel.ESPERADOS, 3, "Documento")]
    assert "Es obligatorio" in mensajes[(excel.ESPERADOS, 4, "Expediente")]


def test_un_campo_obligatorio_vacio_en_un_elemento_nuevo(db):
    resultado = errores(libro(documentos=[["DNI"]], campos=[["DNI", "nif"]]))
    assert resultado == [(excel.CAMPOS, 2, "Etiqueta", "Este campo es obligatorio.")]


def test_conservacion_que_borraria_solicitudes_exige_confirmar(solicitud, tipo):  # noqa: F811
    antiguedad(31)
    fichero = libro(expedientes=[["001234", None, None, None, "Plazo propio", 30]])
    (error,) = errores(fichero)
    assert error[:3] == (excel.EXPEDIENTES, 2, "Conservación")
    assert "se borrarían ya 1" in error[3] and "marca la confirmación" in error[3]
    fichero.seek(0)
    importar(fichero, confirmar=True)
    tipo.refresh_from_db()
    assert (tipo.conservacion, tipo.conservacion_dias) == ("dias", 30)


@pytest.mark.parametrize(
    ("hojas", "esperado"),
    [
        ({"Hoja1": [["a"]]}, ("Hoja1", None, "", "Hoja desconocida")),
        ({"Hoja1": []}, ("Hoja1", None, "", "Hoja desconocida")),
        ({}, ("", None, "", "ninguna hoja de configuración")),
    ],
)
def test_hojas_no_validas(db, hojas, esperado):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for nombre, filas in hojas.items():
        hoja = wb.create_sheet(nombre)
        for f in filas:
            hoja.append(f)
    if not hojas:
        wb.create_sheet(excel.INSTRUCCIONES)
    salida = io.BytesIO()
    wb.save(salida)
    (error,) = errores(salida)
    assert error[:3] == esperado[:3] and esperado[3] in error[3]


def test_cabeceras_no_validas(db):
    wb = openpyxl.Workbook()
    hoja = wb.active
    hoja.title = excel.DOCUMENTOS
    hoja.append(["nombre", "Descripción", "Descripción", "Color"])
    otra = wb.create_sheet(excel.CAMPOS)
    otra.append(CABECERAS[excel.CAMPOS])
    otra.append(["DNI", "mal clave", "x"])
    salida = io.BytesIO()
    wb.save(salida)
    # Con la estructura mal no se comprueban las filas: se informa de todas las hojas.
    assert errores(salida) == [
        (excel.DOCUMENTOS, 1, "Descripción", "Columna repetida."),
        (excel.DOCUMENTOS, 1, "Color", "Columna desconocida."),
        (excel.DOCUMENTOS, 1, "Generar resumen", "Falta la columna."),
        (excel.DOCUMENTOS, 1, "Pregunta", "Falta la columna."),
    ]


def test_demasiadas_filas(db, monkeypatch):
    monkeypatch.setattr(excel, "MAX_FILAS", 3)
    resultado = errores(libro(documentos=[[f"D{i}"] for i in range(5)]))
    assert resultado == [(excel.DOCUMENTOS, None, "", "Tiene más de 3 filas.")]


@pytest.mark.parametrize(
    "contenido",
    [b"", b"no es un excel", b"PK\x03\x04roto", b"texto;csv\n"],
)
def test_no_es_un_excel(db, contenido):
    ((_, _, _, mensaje),) = errores(io.BytesIO(contenido))
    assert "Excel" in mensaje


def test_zip_que_no_es_un_libro(db):
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w") as z:
        z.writestr("hola.txt", "hola")
    ((_, _, _, mensaje),) = errores(salida)
    assert mensaje == "No se puede leer el fichero de Excel (.xlsx)."


def test_bomba_de_descompresion(db):
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", b"\0" * (excel.MAX_DESCOMPRIMIDO + 1))
    assert salida.tell() < excel.MAX_BYTES
    ((_, _, _, mensaje),) = errores(salida)
    assert "demasiado grande una vez descomprimido" in mensaje


def test_fichero_demasiado_grande(db, monkeypatch):
    monkeypatch.setattr(excel, "MAX_BYTES", 100)
    ((_, _, _, mensaje),) = errores(libro(documentos=[]))
    assert "supera los" in mensaje


def test_el_xml_se_lee_sin_entidades_externas():
    assert openpyxl.xml.DEFUSEDXML


# --- Vista de importación


def subir(admin, contenido, **otros):
    fichero = SimpleUploadedFile("config.xlsx", contenido.getvalue(), excel.TIPO_XLSX)
    return admin.post("/admin/excel/importar/", {"fichero": fichero, **otros}, follow=True)


def test_importar_desde_la_web(admin):
    assert admin.get("/admin/excel/importar/").status_code == 200
    r = subir(admin, libro(documentos=[["DNI"]], campos=[["DNI", "nif", "NIF"]]))
    html = r.content.decode()
    assert "Importado. Documentos: 1 nuevos; Campos: 1 nuevos" in html
    evento = Evento.objects.get(accion="importar configuración")
    assert evento.detalle == "Documentos: 1 nuevos; Campos: 1 nuevos"
    assert evento.nombre == "emergencia"


def test_importar_con_errores_desde_la_web(admin):
    r = subir(admin, libro(documentos=[["DNI"], ["otro"]], campos=[["<b>Nada</b>", "a", "A"]]))
    html = r.content.decode()
    assert "No se ha importado nada: 2 errores" in html
    assert "<td>Documentos</td><td>3</td><td>Nombre</td>" in html
    assert "No existe «&lt;b&gt;Nada&lt;/b&gt;»" in html and "<b>Nada" not in html
    assert not TipoDocumento.objects.exists()
    assert not Evento.objects.filter(accion="importar configuración").exists()


def test_errores_visibles_limitados(admin, monkeypatch):
    monkeypatch.setattr(excel, "MAX_ERRORES_VISIBLES", 2)
    html = subir(admin, libro(documentos=[["otro"], ["Otro"], ["OTRO"]])).content.decode()
    assert "3 errores" in html and "Y 1 más." in html


def test_confirmar_desde_la_web(admin, solicitud, tipo):  # noqa: F811
    antiguedad(31)

    def fichero():
        return libro(expedientes=[["001234", None, None, None, "Plazo propio", 30]])

    assert "marca la confirmación" in subir(admin, fichero()).content.decode()
    subir(admin, fichero(), confirmar="on")
    tipo.refresh_from_db()
    assert tipo.conservacion_dias == 30


def test_importar_sin_fichero(admin):
    r = admin.post("/admin/excel/importar/", {})
    assert "errorlist" in r.content.decode()


# --- Accesibilidad del libro (#42)


@pytest.mark.django_db
def test_libro_accesible_con_datos(dni):
    from apariencia.models import Apariencia

    Apariencia(pk=1, organizacion="Ayuntamiento de Ejemplo").save()
    # hc: hoja de cálculo
    hc = openpyxl.load_workbook(io.BytesIO(excel.exportar()))
    assert hc.properties.title == "Configuración de tipos de expediente y de documento"
    assert hc.properties.language == "es-ES"
    assert hc.properties.creator == "Ayuntamiento de Ejemplo"
    assert hc.sheetnames[0] == excel.INSTRUCCIONES
    assert hc[excel.INSTRUCCIONES]["A1"].style == "Title"
    tablas = {h: list(hc[h].tables.items()) for h in excel.HOJAS}
    assert tablas[excel.DOCUMENTOS] == [("Documentos", "A1:D2")]
    assert tablas[excel.CAMPOS] == [("Campos", "A1:F3")]  # nif y caducidad
    assert tablas[excel.ESPERADOS][0][0] == "Documentosesperados"
    for h in excel.HOJAS:
        assert hc[h].print_title_rows == "$1:$1"


@pytest.mark.django_db
def test_plantilla_vacia_con_tablas_que_se_importa():
    contenido = excel.exportar(None)
    hc = openpyxl.load_workbook(io.BytesIO(contenido))
    assert list(hc[excel.EXPEDIENTES].tables.items()) == [("Expedientes", "A1:G2")]
    # Filas escritas debajo de la tabla, como al añadirlas a mano.
    hc[excel.DOCUMENTOS].append(["Nuevo", "", "No", ""])
    salida = io.BytesIO()
    hc.save(salida)
    resumen = excel.importar(salida)
    assert TipoDocumento.objects.get().nombre == "Nuevo" and "1 nuevos" in str(resumen)
