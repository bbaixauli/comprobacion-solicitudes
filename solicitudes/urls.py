from django.urls import path

from . import views

urlpatterns = [
    path("", views.inicio, name="inicio"),
    path("subir/", views.subir, name="subir"),
    path("solicitudes/<str:numero>/", views.detalle, name="detalle"),
    path("ficheros/<int:pk>/texto/", views.texto, name="texto"),
    path("ficheros/<int:pk>/reintentar/", views.reintentar, name="reintentar"),
    path("ficheros/<int:pk>/separar/", views.separar, name="separar"),
    path("ficheros/<int:pk>/pdf/", views.pdf, name="pdf"),
    path("ficheros/<int:pk>/paginas/<int:numero>/", views.pagina, name="pagina"),
    path("solicitudes/<str:numero>/analizar/", views.analizar_todo, name="analizar_todo"),
    path("solicitudes/<str:numero>/aportar/", views.aportar_documentos, name="aportar"),
    path("solicitudes/<str:numero>/informes/", views.generar, name="generar"),
    path("informes/<int:pk>/", views.informe, name="informe"),
    path("informes/<int:pk>/reintentar/", views.reintentar_informe, name="reintentar_informe"),
    path("documentos/<int:pk>/", views.documento, name="revisar"),
    path("documentos/<int:pk>/tipo/", views.corregir_tipo, name="corregir_tipo"),
    path("documentos/<int:pk>/reemplazar/", views.reemplazar_documento, name="reemplazar"),
    path("documentos/<int:pk>/campos/", views.corregir_campos, name="corregir_campos"),
    path("documentos/<int:pk>/analizar/", views.analizar, name="analizar"),
    path("documentos/<int:pk>/validar-firmas/", views.validar_firmas, name="validar_firmas"),
]
