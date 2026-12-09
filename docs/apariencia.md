# Apariencia

En **Administración → Apariencia** se configuran los colores, la tipografía, el logo, el icono de la pestaña y los textos comunes (nombre de la aplicación, organización, aviso en la pantalla de acceso, ayuda y pie). Los cambios se ven al guardar; la vista previa los muestra antes.

Por defecto la aplicación tiene un aspecto genérico. Los estilos siguen el *Manual de estilos para aplicaciones internas* del Ayuntamiento de Valladolid: estructura de página, botones, formularios, tablas, foco visible y accesibilidad WCAG 2.1 AA.

## Contraste
La pantalla calcula el contraste de cada combinación de colores que usa la aplicación. La accesibilidad exige 4,5:1 en el texto y 3:1 en los bordes de los controles y el foco. Si alguna no llega, **se guarda igualmente** y se avisa: la aplicación dejaría de cumplir el manual hasta corregirlo.

**Restablecer los valores por defecto** vuelve a los colores, las fuentes y el logo genéricos y quita el icono propio; los textos se conservan.

## Valores para el Ayuntamiento de Valladolid
Según el manual de estilos (§2 y §3). Todas las combinaciones cumplen el contraste.

### Colores
| Campo | Por defecto | Ayuntamiento de Valladolid | Uso |
|---|---|---|---|
| Marca | `#1f3a5f` | `#980046` | Cabecera, botón principal y elemento activo. |
| Marca oscuro | `#142840` | `#4e1036` | Botón principal al pasar el ratón. |
| Marca suave | `#eaf0f7` | `#fbeff4` | Fondo de la sección activa y de las cabeceras de tabla. |
| Enlace | `#1f4f8a` | `#7a0038` | Enlaces en el texto. |
| Texto | `#1d2733` | `#1f1a1c` | Texto principal. |
| Texto secundario | `#56616f` | `#5c5458` | Ayudas y datos complementarios. |
| Borde de los controles | `#7b8594` | `#8a8286` | Campos y casillas. |
| Fondo de página | `#f6f7f9` | `#ffffff` |  |
| Fondo de paneles | `#ffffff` | `#f6f3f4` | Formularios, tablas y tarjetas. |
| Foco | `#005fcc` | `#005fcc` | Anillo que señala el elemento activo con el teclado. |
| Error | `#b3261e` | `#b3261e` | Errores y botones de borrar. |
| Éxito | `#17632f` | `#1e6b3a` | Confirmaciones. |
| Aviso | `#8a5a00` | `#8a5a00` | Advertencias. |
| Información | `#0b5c8a` | `#0b5c8a` | Mensajes informativos. |

No deben usarse los colores del escudo (rojos, amarillos, verde, azul claro) en la interfaz: se confunden con los estados y algunos no alcanzan el contraste.

### Tipografía
| Campo | Valor |
|---|---|
| Fuente principal | `"Trebuchet MS", "Segoe UI", Arial, sans-serif` |
| Fuente para código | `Consolas, "Courier New", monospace` |

Trebuchet MS está instalada en los puestos Windows municipales: no se descargan fuentes web.

### Logo e icono
- **Logo**: el escudo oficial en SVG, descargado de la [página de identidad corporativa](https://www.valladolid.es/es/temas/hacemos/identidad-corporativa), en la versión **en negativo** (blanca), porque va sobre la cabecera de color, y en la versión de una línea, que es la indicada para cabeceras. Nunca redibujado, deformado ni recoloreado, ni los logotipos «en tu corazón» o «VA!».
- Se muestra a 40 píxeles de alto, el mínimo del manual para el identificador con texto, con su zona de protección.
- **Icono de la pestaña**: el símbolo del escudo en SVG, cuadrado.

Los SVG no pueden contener código, enlaces externos ni imágenes incrustadas; si el fichero oficial las tiene, hay que exportarlo de nuevo como vectores.

### Textos
| Campo | Valor |
|---|---|
| Organización | Ayuntamiento de Valladolid |
| Nombre de la aplicación | El que figure en el catálogo de aplicaciones |
| Aviso en la pantalla de acceso | Uso exclusivo para fines municipales. La actividad queda registrada. |
| Unidad responsable | El servicio que figure en el organigrama oficial |
| Declaración de accesibilidad | La dirección de la declaración publicada (RD 1112/2018, art. 15) |
| Canal de soporte | El del centro de atención a usuarios |
| Ayuda | La página de ayuda de la aplicación |

Con la organización, el título de cada página sigue el patrón del manual: «Página – Aplicación – Ayuntamiento de Valladolid».
