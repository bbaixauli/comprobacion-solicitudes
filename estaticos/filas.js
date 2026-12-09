// El botón empieza oculto: sin este script no haría nada.
document.querySelectorAll("[data-anadir]").forEach((boton) => {
  boton.hidden = false;
  boton.addEventListener("click", () => {
    const prefijo = boton.dataset.anadir;
    const total = document.getElementById(`id_${prefijo}-TOTAL_FORMS`);
    const plantilla = document.getElementById(`fila-${prefijo}`);
    const tabla = document.querySelector(`[data-filas="${prefijo}"]`);
    const cuerpo = document.createElement("tbody");
    cuerpo.innerHTML = plantilla.innerHTML.replaceAll("__prefix__", total.value);
    const fila = cuerpo.firstElementChild;
    tabla.tBodies[0].append(fila);
    const orden = fila.querySelector('[name$="-orden"]');
    if (orden) orden.value = (Number(total.value) + 1) * 10;
    total.value = Number(total.value) + 1;
    fila.querySelector("select, input:not([type=hidden])")?.focus();
  });
});
