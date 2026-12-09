import os
import tomllib
from pathlib import Path

from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def lista(nombre, defecto=""):
    return [v.strip() for v in os.environ.get(nombre, defecto).split(",") if v.strip()]


DEBUG = os.environ.get("DEBUG", "0") == "1"
SECRET_KEY = os.environ.get("SECRET_KEY", "")
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured("SECRET_KEY es obligatoria cuando DEBUG no está activo")
    SECRET_KEY = "solo-desarrollo"  # noqa: S105

# Cifra los secretos guardados en base de datos. Si se pierde, hay que volver a introducirlos.
CLAVE_MAESTRA = os.environ.get("CLAVE_MAESTRA", "")
if not CLAVE_MAESTRA and DEBUG:
    CLAVE_MAESTRA = "c29sby1kZXNhcnJvbGxvLXNvbG8tZGVzYXJyb2xsby4="
try:
    Fernet(CLAVE_MAESTRA)
except ValueError:
    raise ImproperlyConfigured("CLAVE_MAESTRA ausente o no válida (clave Fernet)") from None

ALLOWED_HOSTS = lista("ALLOWED_HOSTS", "localhost,127.0.0.1")
CSRF_TRUSTED_ORIGINS = lista("CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.forms",
    "procrastinate.contrib.django",
    "auditoria",
    "cuentas",
    "configuracion",
    "solicitudes",
    "operacion",
    "api",
    "apariencia",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "config.cabeceras.CabecerasMiddleware",
    "auditoria.middleware.AuditoriaMiddleware",
    "django.contrib.auth.middleware.LoginRequiredMiddleware",
    "cuentas.permisos.RolMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "plantillas"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "config.contexto.aplicacion",
            ],
            "builtins": ["config.filtros"],
        },
    }
]

# Plantillas propias de formulario: etiqueta con «(obligatorio)» y resumen de errores.
FORM_RENDERER = "django.forms.renderers.TemplatesSetting"
NOMBRE_APLICACION = "Comprobación de solicitudes"
with open(BASE_DIR / "pyproject.toml", "rb") as _f:
    VERSION = tomllib.load(_f)["project"]["version"]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("POSTGRES_DB", "solicitudes"),
        "USER": os.environ.get("POSTGRES_USER", "solicitudes"),
        "PASSWORD": os.environ.get("POSTGRES_PASSWORD", ""),
        "HOST": os.environ.get("POSTGRES_HOST", "localhost"),
        "PORT": os.environ.get("POSTGRES_PORT", "5432"),
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "cuentas.Usuario"
AUTHENTICATION_BACKENDS = ["cuentas.backends.LocalBackend", "cuentas.backends.ADBackend"]
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 14},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
]
LOGIN_URL = "entrar"
LOGIN_REDIRECT_URL = "inicio"
LOGOUT_REDIRECT_URL = "entrar"
# El rol se lee de AD al entrar: limita cuánto tarda en aplicarse un cambio de grupo.
SESSION_COOKIE_AGE = 8 * 3600
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = not DEBUG

# Solo si hay un proxy que fija siempre esta cabecera; si no, la podría falsear el cliente.
if os.environ.get("PROXY_HTTPS", "0") == "1":
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
NUM_PROXIES = int(os.environ.get("NUM_PROXIES", "0"))
SECURE_SSL_REDIRECT = not DEBUG
# La API no se redirige: responde con un error (ver api/autenticacion.py).
SECURE_REDIRECT_EXEMPT = [r"^salud/$", r"^api/"]
SECURE_HSTS_SECONDS = int(os.environ.get("HSTS_SEGUNDOS", "0" if DEBUG else "31536000"))
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
X_FRAME_OPTIONS = "DENY"

LANGUAGE_CODE = "es"
TIME_ZONE = "Europe/Madrid"
FORMAT_MODULE_PATH = ["config.formatos"]
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "estaticos"]
STATIC_ROOT = BASE_DIR / "staticfiles"
# Fuera de cualquier URL pública: los ficheros se sirven solo desde vistas con permisos.
MEDIA_ROOT = os.environ.get("DATOS_DIR", BASE_DIR / "datos")
OCR_IDIOMAS = "spa+cat"
FILE_UPLOAD_HANDLERS = [
    "solicitudes.subida.LimiteUploadHandler",
    "django.core.files.uploadhandler.TemporaryFileUploadHandler",
]

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"consola": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["consola"], "level": "INFO"},
}
