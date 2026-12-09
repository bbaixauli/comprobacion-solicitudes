from django.conf import settings
from django.utils.functional import SimpleLazyObject


def aplicacion(request):
    """Datos comunes de la cabecera, la navegación y el pie."""
    from apariencia.models import Apariencia

    coincidencia = getattr(request, "resolver_match", None)
    ruta = coincidencia.route if coincidencia else ""
    return {
        "apariencia": SimpleLazyObject(Apariencia.para_mostrar),
        "version": settings.VERSION,
        "seccion": "administracion" if ruta.startswith("admin/") else "solicitudes",
        "pagina_actual": coincidencia.url_name if coincidencia else "",
    }
