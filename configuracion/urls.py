from django.urls import path

from . import views

urlpatterns = [
    path("", views.administracion, name="administracion"),
    path("expedientes/", views.expedientes, name="expedientes"),
    path("expedientes/borrar/", views.expedientes_borrar, name="expedientes_borrar"),
    path("expedientes/nuevo/", views.expediente, name="expediente_nuevo"),
    path("expedientes/<int:pk>/", views.expediente, name="expediente"),
    path("expedientes/<int:pk>/clonar/", views.expediente_clonar, name="expediente_clonar"),
    path("expedientes/<int:pk>/borrar/", views.expediente_borrar, name="expediente_borrar"),
    path("documentos/", views.documentos, name="documentos"),
    path("documentos/borrar/", views.documentos_borrar, name="documentos_borrar"),
    path("documentos/nuevo/", views.documento, name="documento_nuevo"),
    path("documentos/<int:pk>/", views.documento, name="documento"),
    path("documentos/<int:pk>/borrar/", views.documento_borrar, name="documento_borrar"),
    path("excel/exportar/", views.excel_exportar, name="excel_exportar"),
    path("excel/plantilla/", views.excel_plantilla, name="excel_plantilla"),
    path("excel/importar/", views.excel_importar, name="excel_importar"),
    path("llm/", views.config_llm, name="config_llm"),
    path("afirma/", views.config_afirma, name="config_afirma"),
    path("limites/", views.limites, name="limites"),
]
