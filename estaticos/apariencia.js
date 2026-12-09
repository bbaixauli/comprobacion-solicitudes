// Vista previa de la apariencia y selector de color junto a cada campo #rrggbb.
// Cambia variables CSS con style.setProperty, que la política de seguridad permite.
const vista = document.getElementById("vista-previa");
const HEX = /^#[0-9a-fA-F]{6}$/;

document.querySelectorAll("#apariencia [data-token]").forEach((campo) => {
  const variable = `--${campo.dataset.token}`;
  const aplicar = () => {
    const valor = campo.value.trim();
    if (variable.startsWith("--color-") ? HEX.test(valor) : valor) {
      vista.style.setProperty(variable, valor);
    }
  };
  if (variable.startsWith("--color-")) {
    // El campo de texto sigue siendo el que se envía; el selector es una ayuda.
    const selector = document.createElement("input");
    selector.type = "color";
    selector.className = "selector-color";
    selector.setAttribute("aria-label", `Elegir ${campo.labels[0]?.firstChild?.textContent.trim() ?? "color"}`);
    if (HEX.test(campo.value)) selector.value = campo.value.toLowerCase();
    selector.addEventListener("input", () => {
      campo.value = selector.value;
      aplicar();
    });
    campo.addEventListener("input", () => {
      if (HEX.test(campo.value.trim())) selector.value = campo.value.trim().toLowerCase();
    });
    campo.after(selector);
  }
  campo.addEventListener("input", aplicar);
  aplicar();
});
