# Operación

## Copias
```sh
desplegar/copia.sh /ruta/copias 14     # conserva las 14 últimas
```
Guarda la base de datos, los ficheros y sus sumas. Programa su ejecución diaria. Ten en cuenta:
- Contienen **datos personales**: guárdalas cifradas y fuera de este equipo.
- No incluyen `.env`. Sin `CLAVE_MAESTRA` se recupera todo menos las contraseñas de LDAP y LLM.
- Un expediente borrado por conservación sigue en las copias hasta que se roten.

## Restauración
En una instalación **nueva** con el mismo `.env`:
```sh
desplegar/restaurar.sh /ruta/copias/20261203-030000
```
Comprueba las sumas, se niega a escribir sobre datos existentes y al final verifica todos los ficheros. Ensáyala periódicamente: una copia sin probar no es una copia.

Con otro proyecto o ficheros de Compose, ambos guiones respetan `COMPOSE_PROJECT_NAME`, `COMPOSE_FILE` y `COMPOSE_ENV_FILES`.

## Vigilancia
- `/salud/`: 200 si la aplicación y la base de datos responden; 503 si no.
- **Estado**, en la aplicación: procesos, cola, errores, LLM y disco.
- Registros: `docker compose logs`. No contienen documentos ni contraseñas.

## Incidencias

| Síntoma | Qué mirar |
|---|---|
| Todo queda «Procesando» | **Estado**: ¿hay procesos? Arranca `worker` y `worker-llm` |
| Documentos «Sin analizar» con error | El mensaje. Suele ser el LLM: **LLM → Probar conexión** y después «Analizar todo de nuevo» |
| «Se ha interrumpido varias veces» | El elemento tumba el proceso tres veces, normalmente por memoria. Revisa los registros |
| «No se puede conectar con el servidor» | El mensaje da la causa. **LLM** o **Active Directory → Diagnosticar** muestra red, proxy y certificados |
| Nadie puede entrar | Usa la cuenta de emergencia y prueba la conexión en **Active Directory** |
| «Demasiados intentos» | Se libera a los 15 minutos. Límites: 5 fallos por usuario y dirección, 20 por usuario y 50 por dirección |
| «La CLAVE_MAESTRA no es la original» | Recupera la anterior o vuelve a escribir las contraseñas |
| Un proceso automático no puede enviar | **API**: ¿está activa?, ¿el token sigue vigente?, ¿admite esa dirección y ese tipo? **Auditoría** indica el motivo |
| Errores de HTTPS en bucle | El proxy no envía `X-Forwarded-Proto`, o falta `PROXY_HTTPS=1` |

## Tareas interrumpidas
Si un proceso muere, cada dos minutos se busca lo que quedó a medias y se vuelve a encolar; tarda unos cinco minutos en total. Tras tres interrupciones, el elemento queda en error. Al parar los contenedores se espera hasta un minuto a que termine lo que está en marcha.

## Conservación
La limpieza se ejecuta a las 3:00, hora de Madrid. Para ver qué se borraría, o hacerlo ya:
```sh
docker compose exec web python manage.py purgar --simular
docker compose exec web python manage.py purgar
```

## Órdenes

| Orden (`docker compose exec web python manage.py …`) | Para |
|---|---|
| `crear_cuenta_emergencia NOMBRE` | Crear la cuenta local o cambiar su contraseña |
| `verificar_ficheros` | Comprobar que los ficheros existen y no han cambiado |
| `purgar [--simular]` | Borrar lo vencido |
| `evaluar CARPETA` | Medir la calidad del análisis |
| `comprobar_firmas [--todos]` | Comprobar las firmas electrónicas de los PDF recibidos antes de la versión que las comprueba; con `--todos`, también las ya comprobadas. Los informes de esos expedientes pasan a «desactualizados»: hay información nueva |
| `validar_firmas [--todos]` | Validar con @firma las firmas que aún no tienen resultado (por ejemplo, las recibidas antes de activarlo o las que quedaron pendientes porque @firma no respondía); con `--todos`, también las ya validadas |

## Rendimiento
Medido en un equipo de 16 núcleos, con páginas escaneadas densas, LLM simulado y 20 personas consultando durante la carga: 1 página por segundo con `WORKER_CONCURRENCIA=2` y 2,6 con 8. Las consultas tardaron 0,10 s de mediana y 0,22 s en el percentil 95. Con un LLM real, su velocidad suele ser el límite.

Para repetirlo: [tests/carga.py](../tests/carga.py).
