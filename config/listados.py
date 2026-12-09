"""Paginación y ordenación de los listados (manual de estilos, §4.5).

Parámetros de la URL, que se conservan entre sí y con los filtros:
- `pagina`: número de página.
- `por_pagina`: 10, 25, 50 o 100 filas; 25 si no se indica o no es uno de esos.
- `orden`: clave de una columna ordenable, con «-» delante si es descendente.
"""

from dataclasses import dataclass

from django.core.paginator import Paginator

TAMANOS = (10, 25, 50, 100)
POR_DEFECTO = 25


@dataclass(frozen=True)
class Columna:
    clave: str
    titulo: str
    # Campos por los que se ordena; vacío si la columna no es ordenable.
    campos: tuple = ()
    clase: str = ""


class _Cabecera:
    """Lo que la plantilla necesita de una columna."""

    def __init__(self, columna, listado):
        self.titulo, self.clase = columna.titulo, columna.clase
        self.ordenable = bool(columna.campos)
        self.sentido = None
        if listado.orden.lstrip("-") == columna.clave:
            self.sentido = "descending" if listado.orden.startswith("-") else "ascending"
        if self.ordenable:
            # Al pulsar se invierte la columna activa; una nueva empieza en ascendente.
            siguiente = f"-{columna.clave}" if self.sentido == "ascending" else columna.clave
            self.accion = "descendente" if self.sentido == "ascending" else "ascendente"
            self.url = listado.url(orden=siguiente, pagina=None)


class Listado:
    def __init__(self, request, consulta, columnas, orden):
        """`orden` es el orden por defecto, con la misma forma que el parámetro de la URL."""
        self._get = request.GET
        self._columnas = {c.clave: c for c in columnas}
        self._lista = columnas
        self.por_pagina = _entero(self._get.get("por_pagina"))
        if self.por_pagina not in TAMANOS:
            self.por_pagina = POR_DEFECTO
        pedido = self._get.get("orden", "")
        self.orden = pedido if self._ordenable(pedido) else orden
        descendente = self.orden.startswith("-")
        campos = [
            f"-{c}" if descendente else c for c in self._columnas[self.orden.lstrip("-")].campos
        ]
        # La clave primaria desempata: sin ella, una fila podría salir en dos páginas.
        consulta = consulta.order_by(*campos, "-pk" if descendente else "pk")
        self.pagina = Paginator(consulta, self.por_pagina).get_page(self._get.get("pagina"))
        self.tamanos = TAMANOS

    def _ordenable(self, valor):
        columna = self._columnas.get(valor.removeprefix("-"))
        return bool(columna and columna.campos)

    def __iter__(self):
        return iter(self.pagina)

    def __len__(self):
        return len(self.pagina)

    @property
    def columnas(self):
        return [_Cabecera(c, self) for c in self._lista]

    @property
    def total(self):
        return self.pagina.paginator.count

    @property
    def desde(self):
        return self.pagina.start_index()

    @property
    def hasta(self):
        return self.pagina.end_index()

    def url(self, **cambios):
        """Consulta actual con esos parámetros cambiados; None quita el parámetro."""
        parametros = self._get.copy()
        for clave, valor in cambios.items():
            parametros.pop(clave, None)
            if valor is not None:
                parametros[clave] = valor
        return f"?{parametros.urlencode()}"

    @property
    def paginas(self):
        """Números de página para enlazar, con None donde se omiten varias."""
        n = self.pagina.number
        rango = self.pagina.paginator.get_elided_page_range(n, on_each_side=2, on_ends=1)
        return [(p, self.url(pagina=p)) if isinstance(p, int) else (None, None) for p in rango]

    @property
    def anterior(self):
        return (
            self.url(pagina=self.pagina.previous_page_number())
            if self.pagina.has_previous()
            else None
        )

    @property
    def siguiente(self):
        return self.url(pagina=self.pagina.next_page_number()) if self.pagina.has_next() else None

    def ocultos(self, *quitar):
        """Parámetros actuales salvo esos, para repetirlos en un formulario GET."""
        return [
            (clave, valor)
            for clave, valores in self._get.lists()
            if clave not in quitar
            for valor in valores
        ]

    @property
    def para_filtro(self):
        """Lo que conserva un formulario de filtro: el orden y el tamaño, no la página."""
        return [(c, v) for c, v in self.ocultos() if c in ("orden", "por_pagina")]

    @property
    def para_tamano(self):
        return self.ocultos("pagina", "por_pagina")


def _entero(valor):
    try:
        return int(valor)
    except (TypeError, ValueError):
        return None
