import os
import re
import threading

import pytest
from django.db import connection
from playwright.sync_api import Error
from procrastinate.contrib.django.models import ProcrastinateJob

from configuracion.models import (
    CampoDocumento,
    ConfigLLM,
    DocumentoEsperado,
    TipoDocumento,
    TipoExpediente,
)
from solicitudes.models import Documento

pytestmark = [pytest.mark.navegador, pytest.mark.django_db(transaction=True)]


def esperar(pagina, expresion, segundos=15):
    """wait_for_function usa eval, que la CSP de la aplicación bloquea."""
    for _ in range(segundos * 10):
        try:
            if pagina.evaluate(expresion):
                return
        except Error:  # la página se está recargando
            pass
        pagina.wait_for_timeout(100)
    pytest.fail(f"No se cumple: {expresion}")


@pytest.fixture
def pagina(live_server, crear_usuario, monkeypatch):
    from playwright.sync_api import sync_playwright

    # Playwright mantiene un bucle asíncrono en este hilo.
    monkeypatch.setenv("DJANGO_ALLOW_ASYNC_UNSAFE", "1")
    crear_usuario("emergencia", "admin")
    ruta = os.environ["NAVEGADOR"]
    with sync_playwright() as p:
        navegador = p.chromium.launch(executable_path=ruta if ruta != "1" else None)
        pagina = navegador.new_page(base_url=live_server.url)
        errores = []
        pagina.on("pageerror", lambda e: errores.append(str(e)))
        pagina.goto("/")
        pagina.fill("[name=username]", "emergencia")
        pagina.fill("[name=password]", "clave-local-larga")
        pagina.click("button:text-is('Entrar')")
        pagina.wait_for_url(live_server.url + "/")
        yield pagina
        assert errores == []
        navegador.close()


def test_definir_un_expediente_completo(pagina):
    pagina.click("nav >> text=Administración")
    pagina.click("text=Tipos de documento")
    pagina.click("text=Crear tipo de documento")
    pagina.fill("[name=nombre]", "DNI")
    for i, clave in enumerate(("nif", "caducidad")):
        pagina.click("text=Añadir fila")
        pagina.fill(f"[name=filas-{i}-clave]", clave)
        pagina.fill(f"[name=filas-{i}-etiqueta]", clave.upper())
    pagina.click("button:text-is('Guardar tipo de documento')")
    pagina.wait_for_selector("text=Cambios guardados")
    assert [c.clave for c in TipoDocumento.objects.get().campos.all()] == ["nif", "caducidad"]

    # Añadir y quitar sobre un documento ya guardado.
    pagina.check("[name=filas-0-DELETE]")
    pagina.click("text=Añadir fila")
    pagina.fill("[name=filas-2-clave]", "nombre")
    pagina.fill("[name=filas-2-etiqueta]", "Nombre")
    pagina.click("button:text-is('Guardar tipo de documento')")
    pagina.wait_for_load_state()
    pagina.wait_for_selector("text=Cambios guardados")
    claves = [c.clave for c in TipoDocumento.objects.get().campos.all()]
    assert claves == ["caducidad", "nombre"]

    pagina.click("nav >> text=Administración")
    pagina.click("text=Tipos de expediente")
    pagina.click("text=Crear tipo de expediente")
    pagina.fill("[name=codigo]", "000001")
    pagina.fill("[name=nombre]", "Beca")
    pagina.click("text=Añadir fila")
    pagina.select_option("[name=filas-0-tipo_documento]", label="DNI")
    pagina.click("button:text-is('Guardar tipo de expediente')")
    pagina.wait_for_url(re.compile(r"/admin/expedientes/\d+/"))
    esperado = TipoExpediente.objects.get().esperados.get()
    assert esperado.obligatorio
    if os.environ.get("CAPTURA"):
        pagina.screenshot(path=os.environ["CAPTURA"], full_page=True)


def test_subir_procesar_y_ver_texto(pagina, tmp_path, datos):
    from procrastinate.contrib.django import app

    from . import pdfs
    from .test_ingesta import hacer_zip

    TipoExpediente.objects.create(codigo="001234", nombre="Ayuda")
    ruta = tmp_path / "2026-001234-000001.zip"
    ruta.write_bytes(
        hacer_zip({"escaneado.pdf": pdfs.pdf(pdfs.con_sello), "malo.pdf": b"%PDF-1.4 x"}).getvalue()
    )
    pagina.click("text=Subir ZIP")
    pagina.set_input_files("[name=ficheros]", ruta)
    pagina.click("button:text-is('Subir ZIP')")
    pagina.wait_for_selector("text=recibido (aportación 1)")

    def trabajar():  # en otro hilo: Playwright ya ocupa el bucle asíncrono de este
        with app.replace_connector(app.connector.get_worker_connector()) as worker:
            worker.run_worker(wait=False, install_signal_handlers=False, listen_notify=False)

    hilo = threading.Thread(target=trabajar)
    hilo.start()
    hilo.join(60)

    pagina.click("a:text-is('2026-001234-000001')")
    pagina.wait_for_selector("text=El PDF está dañado")
    assert "Revisable" in pagina.content()
    if os.environ.get("CAPTURA"):
        pagina.screenshot(path=os.environ["CAPTURA"], full_page=True)
    pagina.click("text=Ver texto")
    pagina.wait_for_selector("text=SOLICITUD DE AYUDA")
    pagina.go_back()
    pagina.click("text=Reintentar")
    pagina.wait_for_selector("text=Se volverá a procesar")


# Sin esto, el aviso de la copia anterior haría creer que ya ha terminado la nueva.
LIMPIAR_AVISO = "document.getElementById('copiado').textContent = ''"
LEER_HTML = """async () => {
    for (const item of await navigator.clipboard.read()) {
        if (item.types.includes("text/html")) return await (await item.getType("text/html")).text();
    }
    return "";
}"""


def test_subir_revisar_y_corregir(pagina, tmp_path, datos):
    """Caso completo con LLM simulado: subir, ver qué falta, corregir y comprobar."""
    from procrastinate.contrib.django import app

    from . import pdfs
    from .test_analisis import NADA, clasificacion, responder
    from .test_ingesta import hacer_zip
    from .test_llm_conexion import Servidor

    servidor = Servidor()
    config = ConfigLLM(pk=1, url=servidor.url, modelo="m", concurrencia=1)
    config.clave = "x"
    config.save()
    tipo = TipoExpediente.objects.create(codigo="001234", nombre="Ayuda")
    tipos = {}
    for nombre in ("DNI", "Padrón"):
        t = tipos[nombre] = TipoDocumento.objects.create(nombre=nombre)
        CampoDocumento.objects.create(tipo_documento=t, clave="nif", etiqueta="NIF", tipo="nif")
        DocumentoEsperado.objects.create(tipo_expediente=tipo, tipo_documento=t)

    def textual(c):
        c.drawString(60, 700, "DOCUMENTO NACIONAL DE IDENTIDAD, NIF: 12.345.678-Z")

    contenido = {"a.pdf": pdfs.pdf(pdfs.vacia, textual), "b.pdf": pdfs.pdf(pdfs.textual)}
    ruta = tmp_path / "2026-001234-000001.zip"
    ruta.write_bytes(hacer_zip(contenido).getvalue())
    cita = {"valor": "12.345.678-Z", "pagina": 2, "cita": "NIF: 12.345.678-Z"}

    def clasificar(cuerpo):
        es_dni = "NACIONAL" in cuerpo["messages"][1]["content"]
        return clasificacion(f"d{tipos['DNI'].pk}" if es_dni else "otro")

    def extraer(cuerpo):
        return {"nif": cita if "NACIONAL" in cuerpo["messages"][1]["content"] else NADA}

    responder(servidor, clasificar, extraer)

    def trabajar():
        while ProcrastinateJob.objects.filter(status="todo").exists():
            with app.replace_connector(app.connector.get_worker_connector()) as worker:
                worker.run_worker(wait=False, install_signal_handlers=False, listen_notify=False)
        connection.close()

    def esperar_worker():
        hilo = threading.Thread(target=trabajar)
        hilo.start()
        hilo.join(60)

    pagina.click("text=Subir ZIP")
    pagina.set_input_files("[name=ficheros]", ruta)
    pagina.click("button:text-is('Subir ZIP')")
    pagina.wait_for_selector("text=recibido (aportación 1)")
    esperar_worker()
    pagina.click("a:text-is('2026-001234-000001')")
    pagina.wait_for_selector("text=Falta documentación obligatoria")
    assert pagina.locator("[role=alert] li").all_inner_texts() == ["Padrón"]
    if os.environ.get("CAPTURA"):
        pagina.screenshot(path=os.environ["CAPTURA"], full_page=True)

    # Visor: la cita lleva a su página.
    pagina.click("a:text-is('a.pdf')")
    esperar(pagina, "document.getElementById('visor-imagen').naturalWidth > 100")
    pagina.click("text=página 2")
    esperar(
        pagina,
        "document.getElementById('visor-imagen').src.endsWith('/paginas/2/')"
        " && document.getElementById('visor-imagen').complete"
        " && document.getElementById('visor-imagen').naturalWidth > 100",
    )
    if os.environ.get("CAPTURA"):
        pagina.screenshot(path=os.environ["CAPTURA"] + ".doc.png", full_page=True)
    pagina.fill("[name=campo-nif]", "00000000T")
    pagina.click("text=Guardar correcciones")
    pagina.wait_for_selector("text=Extraído: 12345678Z")

    # Corregir el tipo del no reconocido completa la documentación.
    pagina.click("text=← 2026-001234-000001")
    pagina.click("a:text-is('b.pdf') >> nth=0")
    pagina.select_option("[name=tipo]", label="Padrón")
    pagina.click("text=Corregir o confirmar tipo")
    pagina.wait_for_selector("text=Tipo corregido")
    esperar_worker()
    pagina.click("text=← 2026-001234-000001")
    pagina.wait_for_selector("text=Está toda la documentación obligatoria")
    pagina.wait_for_selector("text=00000000T")

    # Informe: generar, editar y copiar.
    servidor.responder = lambda cuerpo: "Informe de prueba"
    pagina.click("text=Generar informe")
    pagina.wait_for_selector("text=Se está generando")
    esperar_worker()
    pagina.wait_for_selector("#id_texto", timeout=15000)  # se actualiza sola
    assert pagina.input_value("#id_texto") == "Informe de prueba"
    pagina.fill("#id_texto", "Informe editado")
    if os.environ.get("CAPTURA"):
        pagina.screenshot(path=os.environ["CAPTURA"] + ".informe.png", full_page=True)
    pagina.click("text=Guardar cambios")
    pagina.wait_for_selector("text=Informe guardado")
    pagina.context.grant_permissions(["clipboard-read", "clipboard-write"])
    for con_permiso in (True, False):
        pagina.evaluate("navigator.clipboard.writeText('')")
        if not con_permiso:  # como en una página sin HTTPS
            pagina.evaluate(
                "() => { navigator.clipboard.write = navigator.clipboard.writeText = "
                "() => Promise.reject(); }"
            )
        pagina.evaluate(LIMPIAR_AVISO)
        pagina.click("text=Copiar informe")
        pagina.wait_for_selector("#copiado:text-is('Copiado')")
        copiado = pagina.evaluate("navigator.clipboard.readText()").replace("\r\n", "\n")
        assert copiado.startswith("DOCUMENTACIÓN DEL EXPEDIENTE 2026-001234-000001")
        assert "padrón".casefold() in copiado.casefold()
        assert "b.pdf (indicado en la revisión)" in copiado
        assert copiado.endswith("\n\nInforme editado")
        # Para Word: títulos y tabla de verdad, con el texto editado como párrafo.
        html = pagina.evaluate(LEER_HTML)
        assert "<h1>Informe 1 de 2026-001234-000001</h1>" in html
        assert '<thead><tr><th scope="col">Documento</th>' in html
        assert "b.pdf (indicado en la revisión)" in html
        assert "<h2>Informe</h2><p>Informe editado</p>" in html.replace("\n", "")
    # Lo escrito no se interpreta como HTML; las líneas en blanco separan párrafos.
    pagina.fill("#id_texto", "<b>uno</b>\ndos\n\ntres")
    pagina.evaluate(LIMPIAR_AVISO)
    pagina.click("text=Copiar informe")
    pagina.wait_for_selector("#copiado:text-is('Copiado')")
    html = pagina.evaluate(LEER_HTML)
    assert "<p>&lt;b&gt;uno&lt;/b&gt;<br>dos</p><p>tres</p>" in html
    servidor.http.shutdown()
    servidor.http.server_close()


def test_visor_con_pagina_ilegible(pagina, crear_fichero):
    f = crear_fichero(estado="procesado", num_paginas=1, archivo="no-existe")
    d = Documento.objects.create(fichero=f, estado="analizado")
    pagina.goto(f"/documentos/{d.pk}/")
    pagina.wait_for_selector("text=No se puede mostrar la página")


def test_la_recarga_no_pierde_el_formulario(pagina, crear_fichero):
    crear_fichero(estado="pendiente").envio.solicitud.recalcular_estado()
    pagina.goto("/solicitudes/2026-001234-000001/")
    pagina.evaluate("window.marca = 1")
    pagina.click("text=Añadir documentación")
    pagina.wait_for_timeout(11000)
    assert pagina.evaluate("window.marca") == 1
    pagina.click("text=Añadir documentación")
    esperar(pagina, "window.marca === undefined")


def test_separar_un_fichero(pagina, crear_fichero, datos):
    from . import pdfs

    datos.mkdir(exist_ok=True)
    (datos / "a").write_bytes(pdfs.pdf(*[pdfs.textual] * 3))
    f = crear_fichero(estado="procesado", num_paginas=3, formato="pdf")
    d = Documento.objects.create(fichero=f, estado="analizado", varios_documentos=True)
    pagina.goto(f"/documentos/{d.pk}/")
    pagina.click("a:text-is('Separar los documentos')")
    esperar(pagina, "[...document.images].every((i) => i.complete && i.naturalWidth > 100)")
    if os.environ.get("CAPTURA"):
        pagina.screenshot(path=os.environ["CAPTURA"], full_page=True)
    pagina.check("[name=inicio][value='3']")
    pagina.click("button:text-is('Guardar separación')")
    pagina.wait_for_selector("text=Documentos en el fichero: 2")
    assert list(f.documentos.values_list("pagina_inicio", "pagina_fin").order_by("pk")) == [
        (1, 2), (3, 3)
    ]  # fmt: skip


def test_borrar_varios_tipos_de_documento(pagina):
    for nombre in ("A", "B", "C"):
        TipoDocumento.objects.create(nombre=nombre)
    pagina.goto("/admin/documentos/")
    todos = pagina.locator("[data-todos]")
    todos.check()
    pagina.uncheck("[aria-label='Seleccionar C']")
    assert todos.evaluate("e => e.indeterminate")
    pagina.click("text=Borrar los seleccionados")
    pagina.click("button.peligro")
    pagina.wait_for_selector("text=Tipos borrados: 2")
    assert list(TipoDocumento.objects.values_list("nombre", flat=True)) == ["C"]


def test_importar_configuracion_desde_excel(pagina, tmp_path):
    from configuracion import excel

    TipoDocumento.objects.create(nombre="DNI")
    ruta = tmp_path / "config.xlsx"
    ruta.write_bytes(excel.exportar())
    TipoDocumento.objects.all().delete()
    pagina.goto("/admin/documentos/")
    pagina.click("text=Importar desde Excel")
    pagina.set_input_files("[name=fichero]", str(ruta))
    pagina.click("button:text-is('Importar configuración')")
    pagina.wait_for_selector("text=Importado. Documentos: 1 nuevos")
    assert TipoDocumento.objects.get().nombre == "DNI"
