from django.urls import path

from . import views

urlpatterns = [
    path("tema.css", views.tema_css, name="tema_css"),
    path("tema/<str:archivo>", views.imagen, name="tema_imagen"),
    path("admin/apariencia/", views.configurar, name="apariencia"),
    path("admin/apariencia/restablecer/", views.restablecer, name="apariencia_restablecer"),
]
