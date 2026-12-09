"""Qué se registra de cada URL. Toda URL debe estar aquí o en SIN_REGISTRO (hay una prueba)."""

# nombre de URL -> (acción al consultar, acción al enviar). None: no se registra.
ACCIONES = {
    "detalle": ("ver solicitud", None),
    "texto": ("ver texto", None),
    "pdf": ("descargar original", None),
    "pagina": ("ver página", None),
    "revisar": ("ver documento", None),
    "informe": ("ver informe", "editar informe"),
    "reintentar": (None, "reprocesar fichero"),
    "analizar": (None, "analizar documento"),
    "analizar_todo": (None, "analizar solicitud"),
    "corregir_tipo": (None, "corregir tipo"),
    "corregir_campos": (None, "corregir datos"),
    "separar": (None, "separar documentos"),
    "reemplazar": (None, "reemplazar documento"),
    "generar": (None, "generar informe"),
    "reintentar_informe": (None, "reintentar informe"),
    "expediente_nuevo": (None, "crear tipo de expediente"),
    "expediente": (None, "editar tipo de expediente"),
    "expediente_clonar": (None, "clonar tipo de expediente"),
    "expediente_borrar": (None, "borrar tipo de expediente"),
    "documento_nuevo": (None, "crear tipo de documento"),
    "documento": (None, "editar tipo de documento"),
    "documento_borrar": (None, "borrar tipo de documento"),
    "excel_exportar": ("exportar configuración", None),
    "config_llm": (None, "configurar LLM"),
    "config_afirma": (None, "configurar @firma"),
    "validar_firmas": (None, "validar firmas con @firma"),
    "apariencia": (None, "configurar apariencia"),
    "apariencia_restablecer": (None, "restablecer apariencia"),
    "limites": (None, "configurar límites"),
    "config_ldap": (None, "configurar directorio"),
    "conservacion": (None, "configurar conservación"),
    "retener": (None, "cambiar retención"),
    "recuperar": (None, "recuperar tareas"),
    "tokens": (None, "configurar API"),
    "token_nuevo": (None, "crear token"),
    "token_revocar": (None, "revocar token"),
    "auditoria": ("consultar auditoría", None),
}
# Listados y formularios vacíos, o lo que se registra en otro sitio: el acceso, con señales; las
# aportaciones y la API, en su código (no hay usuario); el borrado de varios, uno a uno, y la
# importación, con su resumen. La plantilla vacía no tiene datos.
SIN_REGISTRO = {
    "inicio", "administracion", "subir", "aportar", "entrar", "salir", "salud", "expedientes",
    "documentos", "estado",
    "api_envios", "api_envio", "expedientes_borrar", "documentos_borrar",
    "excel_importar", "excel_plantilla", "tema_css", "tema_imagen",
}  # fmt: skip
# Consultas repetidas en poco tiempo (recargas, páginas de un visor) se registran una vez.
REPETICION_MINUTOS = 10
