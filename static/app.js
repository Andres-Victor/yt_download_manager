/* app.js — Lógica de la interfaz de Descargas YouTube */

"use strict";

// ---- Estado global ---------------------------------------------------------

let clave = localStorage.getItem("clave_descargas") || "";
let modoActual = "video";
let idsConocidos = new Set();     // ids que estamos vigilando
let temporizador = null;          // intervalo del sondeo
let config = { requiere_clave: false };

const ETIQUETAS = {
  en_cola: "En cola",
  descargando: "Descargando",
  procesando: "Procesando",
  listo: "Listo",
  descargado: "Guardado",
  error: "Error",
  expirado: "Expirado",
};

const $ = (id) => document.getElementById(id);

// ---- Utilidades ------------------------------------------------------------

function cabeceras() {
  const c = { "Content-Type": "application/json" };
  if (clave) c["X-Clave"] = clave;
  return c;
}

async function llamarAPI(ruta, opciones = {}) {
  const respuesta = await fetch(ruta, { ...opciones, headers: { ...cabeceras(), ...(opciones.headers || {}) } });
  if (respuesta.status === 401) {
    pedirClave("La clave no es correcta o hace falta indicarla.");
    throw new Error("sin autorizacion");
  }
  if (!respuesta.ok) {
    let detalle = `Error ${respuesta.status}`;
    try { detalle = (await respuesta.json()).detail || detalle; } catch (_) { /* sin cuerpo */ }
    throw new Error(detalle);
  }
  return respuesta.json();
}

function pedirClave(mensaje = "") {
  $("seccion-clave").hidden = false;
  $("nota-clave").textContent = mensaje;
  $("seccion-formulario").style.opacity = "0.4";
  $("seccion-formulario").style.pointerEvents = "none";
}

function aceptarClave() {
  clave = $("clave").value.trim();
  localStorage.setItem("clave_descargas", clave);
  $("nota-clave").textContent = "";
  $("seccion-formulario").style.opacity = "";
  $("seccion-formulario").style.pointerEvents = "";
  cargarConfiguracion();
}

// ---- Configuración inicial ---------------------------------------------------

async function cargarConfiguracion() {
  try {
    config = await llamarAPI("/api/config");
    $("motor").textContent =
      `Motor yt-dlp ${config.version_ytdlp} · ${config.descargas_simultaneas} descarga(s) a la vez`;
    if (config.requiere_clave && !clave) {
      pedirClave("Este servicio está protegido con clave.");
    }
  } catch (error) {
    $("motor").textContent = "No se pudo contactar con el servidor.";
  }
}

// ---- Creación de trabajos -----------------------------------------------------

function normalizarLineas(texto) {
  return texto
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => l.length > 0);
}

async function encolar() {
  const urls = normalizarLineas($("urls").value);
  const nota = $("nota-formulario");
  nota.textContent = "";
  nota.classList.remove("error");

  if (urls.length === 0) {
    nota.textContent = "Escribe al menos un enlace.";
    return;
  }

  $("descargar").disabled = true;
  const creados = [];
  const fallidos = [];
  for (const url of urls.slice(0, 20)) {
    try {
      const cuerpo = JSON.stringify({ url, modo: modoActual, calidad: $("calidad").value });
      const r = await llamarAPI("/api/trabajo", { method: "POST", body: cuerpo });
      creados.push(r.id);
      idsConocidos.add(r.id);
    } catch (error) {
      if (error.message === "sin autorizacion") break;
      fallidos.push(`${url} → ${error.message}`);
    }
  }
  $("descargar").disabled = false;

  if (creados.length > 0) $("urls").value = "";
  if (fallidos.length > 0) {
    nota.textContent = fallidos[0];
    nota.classList.add("error");
  }
  if (creados.length > 0) arrancarSondeo();
}

// ---- Sondeo y pintado de tarjetas ---------------------------------------------

function arrancarSondeo() {
  if (temporizador) return;
  temporizador = setInterval(sondear, 1000);
  sondear();
}

async function sondear() {
  if (idsConocidos.size === 0) { detenerSondeo(); return; }
  let datos;
  try {
    datos = await llamarAPI(`/api/estado?ids=${encodeURIComponent([...idsConocidos].join(","))}`);
  } catch (error) {
    if (error.message !== "sin autorizacion") return; // reintento en el siguiente tic
  }
  if (!datos) return;

  const recibidos = new Set();
  for (const t of datos.trabajos) {
    recibidos.add(t.id);
    pintarElemento(t);
    if (["descargado", "error", "expirado"].includes(t.estado)) idsConocidos.delete(t.id);
  }
  // Trabajos desaparecidos (por reinicio del servicio): avisar y soltarlos.
  for (const id of [...idsConocidos]) {
    if (!recibidos.has(id) && !document.getElementById(`elem-${id}`)?.dataset.vivo) {
      marcarPerdido(id);
      idsConocidos.delete(id);
    }
  }
  if (idsConocidos.size === 0) detenerSondeo();
}

function detenerSondeo() {
  clearInterval(temporizador);
  temporizador = null;
}

function marcarPerdido(id) {
  const elem = document.getElementById(`elem-${id}`);
  if (!elem) return;
  elem.dataset.vivo = "0";
  const chip = elem.querySelector(".chip");
  const detalle = elem.querySelector(".detalle");
  if (chip) { chip.className = "chip expirado"; chip.textContent = "Perdido"; }
  if (detalle) detalle.textContent = "El trabajo desapareció (¿se reinició el servicio?). Vuelve a añadirlo.";
}

function pintarElemento(t) {
  let elem = document.getElementById(`elem-${t.id}`);
  if (!elem) {
    elem = document.createElement("div");
    elem.className = "elemento";
    elem.id = `elem-${t.id}`;
    elem.dataset.vivo = "1";
    elem.innerHTML = `
      <div class="cabecera">
        <div class="titulo sin-titulo"></div>
        <span class="chip en-cola"></span>
      </div>
      <div class="barra"><div class="relleno"></div></div>
      <div class="detalle"></div>
      <div class="acciones"></div>`;
    $("cola").prepend(elem);
  }

  const titulo = elem.querySelector(".titulo");
  if (t.titulo) {
    titulo.textContent = t.titulo;
    titulo.classList.remove("sin-titulo");
    titulo.title = t.titulo;
  } else if (titulo.classList.contains("sin-titulo")) {
    titulo.textContent = t.url;
  }

  const chip = elem.querySelector(".chip");
  chip.className = `chip ${t.estado}`;
  chip.textContent = ETIQUETAS[t.estado] || t.estado;

  const barra = elem.querySelector(".barra");
  const relleno = barra.querySelector(".relleno");
  const detalle = elem.querySelector(".detalle");
  const acciones = elem.querySelector(".acciones");

  detalle.classList.remove("error");

  if (t.estado === "descargando" || t.estado === "en_cola") {
    barra.classList.remove("indeterminada");
    relleno.style.width = `${Math.round(t.progreso || 0)}%`;
    detalle.textContent = t.estado === "en_cola"
      ? "Esperando su turno..."
      : (t.detalle || `${Math.round(t.progreso || 0)}% descargado`);
  } else if (t.estado === "procesando") {
    barra.classList.add("indeterminada");
    detalle.textContent = "Uniendo pistas o convirtiendo...";
  } else if (t.estado === "listo") {
    barra.classList.remove("indeterminada");
    relleno.style.width = "100%";
    detalle.textContent = `"${t.nombre_archivo}" listo (${t.expira_en_seg}s antes de borrarse del servidor)`;
    acciones.innerHTML = "";
    const enlace = document.createElement("a");
    enlace.className = "boton guardar";
    enlace.textContent = "Guardar archivo";
    enlace.href = t.descarga_url + (clave ? `?clave=${encodeURIComponent(clave)}` : "");
    acciones.appendChild(enlace);
  } else if (t.estado === "descargado") {
    relleno.style.width = "100%";
    barra.classList.remove("indeterminada");
    detalle.textContent = "Archivo guardado y borrado del servidor.";
    acciones.innerHTML = "";
  } else if (t.estado === "error") {
    barra.classList.remove("indeterminada");
    relleno.style.width = "0%";
    detalle.classList.add("error");
    detalle.innerHTML = escapar(t.error || "Error desconocido") + "<br>" + consejoPara(t.error || "");
    acciones.innerHTML = "";
  } else if (t.estado === "expirado") {
    barra.classList.remove("indeterminada");
    relleno.style.width = "0%";
    detalle.textContent = "El archivo expiró en el servidor. Vuelve a añadir el enlace.";
    acciones.innerHTML = "";
  }
}

function consejoPara(mensaje) {
  const m = mensaje.toLowerCase();
  if (m.includes("sign in to confirm") || m.includes("not a bot")) {
    return "Consejo: el servidor usa una IP de centro de datos y YouTube lo está bloqueando. " +
      "Actualiza yt-dlp (vuelve a desplegar en Render) o configura un archivo de cookies (ver README).";
  }
  if (m.includes("format is not available") || m.includes("requested format")) {
    return "Consejo: versión antigua de yt-dlp en el servidor. Vuelve a desplegar el servicio en Render " +
      "(Render reconstruye e instala la última versión) o activa «Auto-Deploy».";
  }
  return "Consejo: revisa que el enlace sea válido, público y que el video esté disponible.";
}

function escapar(texto) {
  const div = document.createElement("div");
  div.textContent = texto;
  return div.innerHTML;
}

// ---- Eventos -------------------------------------------------------------------

document.querySelectorAll("#modo button").forEach((boton) => {
  boton.addEventListener("click", () => {
    document.querySelectorAll("#modo button").forEach((b) => b.classList.remove("activo"));
    boton.classList.add("activo");
    modoActual = boton.dataset.valor;
    $("grupo-calidad").style.display = modoActual === "audio" ? "none" : "";
  });
});

$("descargar").addEventListener("click", encolar);
$("boton-clave").addEventListener("click", aceptarClave);
$("clave").addEventListener("keydown", (e) => { if (e.key === "Enter") aceptarClave(); });

cargarConfiguracion();
