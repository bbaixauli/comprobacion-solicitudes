// Copia el texto de los campos indicados en data-copiar. Con data-copiar-html copia además
// una versión con formato (títulos y tabla real) para pegarla en Word u otro procesador de
// textos; donde solo se admite texto llega la versión en texto plano.

// Párrafos del texto del campo: separados por líneas en blanco; un salto simple es <br>.
function parrafos(texto) {
  return texto
    .split(/\n\s*\n/)
    .filter((bloque) => bloque.trim())
    .map((bloque) => {
      const p = document.createElement("p");
      bloque.trim().split("\n").forEach((linea, i) => {
        if (i) p.append(document.createElement("br"));
        p.append(linea);
      });
      return p;
    });
}

function conFormato(boton) {
  const plantilla = document.getElementById(boton.dataset.copiarHtml ?? "");
  if (!plantilla) return null;
  const contenido = plantilla.content.cloneNode(true);
  const hueco = contenido.querySelector("[data-parrafos]");
  // textContent y append escapan el texto: lo escrito no se interpreta como HTML.
  hueco?.replaceWith(...parrafos(document.getElementById(boton.dataset.parrafos).value));
  const cuerpo = document.createElement("div");
  cuerpo.append(contenido);
  return `<html lang="es"><head><meta charset="utf-8"></head><body>${cuerpo.innerHTML}</body></html>`;
}

async function escribir(texto, html) {
  if (html) {
    await navigator.clipboard.write([
      new ClipboardItem({
        "text/plain": new Blob([texto], { type: "text/plain" }),
        "text/html": new Blob([html], { type: "text/html" }),
      }),
    ]);
  } else {
    await navigator.clipboard.writeText(texto);
  }
}

// Sin HTTPS no existe navigator.clipboard: el evento copy admite también los dos formatos.
function escribirSinPortapapeles(texto, html) {
  const alCopiar = (evento) => {
    evento.clipboardData.setData("text/plain", texto);
    if (html) evento.clipboardData.setData("text/html", html);
    evento.preventDefault();
  };
  document.addEventListener("copy", alCopiar);
  try {
    return document.execCommand("copy");
  } finally {
    document.removeEventListener("copy", alCopiar);
  }
}

document.querySelectorAll("[data-copiar]").forEach((boton) => {
  boton.addEventListener("click", async () => {
    const aviso = document.getElementById("copiado");
    const texto = boton.dataset.copiar
      .split(" ")
      .map((id) => document.getElementById(id).value)
      .join("\n\n");
    const html = conFormato(boton);
    let copiado = false;
    try {
      await escribir(texto, html);
      copiado = true;
    } catch {
      copiado = escribirSinPortapapeles(texto, html);
    }
    aviso.textContent = copiado ? "Copiado" : "No se ha podido copiar: usa Ctrl+C";
  });
});
