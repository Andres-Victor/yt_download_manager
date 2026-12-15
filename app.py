#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
app.py — Servicio web para descargar videos de YouTube desde cualquier dispositivo.

Diseñado para alojarse en Render (plan gratuito) con el Dockerfile incluido.
El usuario pega URLs en la web, el servidor descarga con yt-dlp y el
dispositivo guarda el archivo. Los archivos se borran del servidor en cuanto
se entregan (o al poco tiempo), porque el disco de Render es efímero.

Variables de entorno
--------------------
    PORT             Puerto HTTP (lo define Render; defecto 3000).
    ACCESS_KEY       Clave de acceso opcional: si se define, la web la pedirá
                     y todas las llamadas a /api/* tendrán que llevarla.
    COOKIES_FILE     Ruta opcional a un cookies.txt (en Render: archivo
                     secreto) para cuando YouTube pida verificación al servidor.
    MAX_SIMULTANEOS  Descargas en paralelo (defecto 1; en el plan gratuito de
                     Render conviene no subirlo).
    DIR_DESCARGAS    Carpeta temporal de trabajo (defecto /tmp/descargas_web).

Aviso: usar solo con contenido propio o con autorización del titular de los
derechos.
"""

from __future__ import annotations

import hmac
import os
import shutil
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

try:
    import yt_dlp
    from fastapi import FastAPI, Header, HTTPException, Query
    from fastapi.responses import FileResponse, JSONResponse
    from pydantic import BaseModel
    from starlette.background import BackgroundTask
    from starlette.staticfiles import StaticFiles
except ImportError as error:
    raise SystemExit(
        f"Falta una dependencia de Python: {error}\n\n"
        "Instálalas todas desde la carpeta del proyecto con:\n"
        "    Windows       : py -m pip install -r requirements.txt\n"
        "                    (si 'py' no existe: python -m pip install -r requirements.txt)\n"
        "    macOS / Linux : python3 -m pip install -r requirements.txt\n\n"
        "Y después arranca con:  py app.py   (o python3 app.py)\n"
    )

# ---------------------------------------------------------------------------
# Configuración
# ---------------------------------------------------------------------------

ACCESS_KEY = os.environ.get("ACCESS_KEY", "").strip()
COOKIE_FILE = os.environ.get("COOKIES_FILE", "").strip()
MAX_SIMULTANEOS = max(1, int(os.environ.get("MAX_SIMULTANEOS", "1")))
DIR_DESCARGAS = Path(os.environ.get("DIR_DESCARGAS", "/tmp/descargas_web"))

# Un archivo ya descargado pero sin recoger se borra a los 15 minutos;
# las entradas terminadas (descargado/error) salen del registro a los 30.
TTL_ARCHIVO_SEG = 15 * 60
TTL_REGISTRO_SEG = 30 * 60
MAX_EN_COLA = 20  # trabajos activos máximos antes de rechazar peticiones

DIR_DESCARGAS.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Descargas YouTube", docs_url=None, redoc_url=None)

# Registro de trabajos en memoria (por eso el Dockerfile arranca con 1 worker).
bloqueo = threading.Lock()
trabajos: dict[str, dict] = {}
semaforo = threading.BoundedSemaphore(MAX_SIMULTANEOS)

# Estados posibles de un trabajo:
#   en_cola -> descargando -> procesando -> listo -> descargado
#                          \-> error          \-> expirado
ESTADOS_ACTIVOS = ("en_cola", "descargando", "procesando")


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

def ahora() -> float:
    return time.time()


def comprobar_clave(x_clave: str | None, clave: str | None) -> None:
    """Si ACCESS_KEY está definida, exige la clave correcta."""
    if not ACCESS_KEY:
        return
    recibida = (x_clave or clave or "")
    if not recibida or not hmac.compare_digest(recibida, ACCESS_KEY):
        raise HTTPException(status_code=401, detail="Clave de acceso incorrecta.")


def es_url_valida(texto: str) -> bool:
    try:
        partes = urlparse(texto)
        return partes.scheme in ("http", "https") and bool(partes.netloc)
    except ValueError:
        return False


def normalizar_calidad(calidad: str) -> str | None:
    """'1080', '1080p' o 'mejor' -> especificación de formato."""
    valor = calidad.strip().lower()
    if valor in ("mejor", "best", "max"):
        return "bestvideo+bestaudio/best"
    try:
        altura = int(valor.rstrip("p"))
    except ValueError:
        return None
    if altura <= 0:
        return None
    return f"bestvideo[height<={altura}]+bestaudio/best[height<={altura}]/best"


def construir_opciones(trabajo: dict) -> dict:
    """Opciones de yt-dlp para un trabajo concreto."""
    carpeta = trabajo["dir"]
    carpeta.mkdir(parents=True, exist_ok=True)
    opciones: dict = {
        "outtmpl": str(carpeta / "%(title)s.%(ext)s"),
        "noplaylist": True,          # de una playlist solo el video indicado
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "retries": 3,
        "socket_timeout": 30,
        "progress_hooks": [crear_gancho(trabajo)],
        "merge_output_format": "mp4",
    }
    if COOKIE_FILE and Path(COOKIE_FILE).is_file():
        opciones["cookiefile"] = COOKIE_FILE

    if trabajo["modo"] == "audio":
        opciones["format"] = "bestaudio/best"
        opciones["postprocessors"] = [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "192",
        }]
    else:
        especificacion = normalizar_calidad(trabajo["calidad"]) or "bestvideo+bestaudio/best"
        opciones["format"] = especificacion
    return opciones


def crear_gancho(trabajo: dict):
    """Devuelve el enganche de progreso que actualiza el trabajo."""
    def gancho(datos: dict) -> None:
        estado = datos.get("status")
        with bloqueo:
            if estado == "downloading":
                trabajo["estado"] = "descargando"
                descargado = datos.get("downloaded_bytes") or 0
                total = datos.get("total_bytes") or datos.get("total_bytes_estimate")
                if total:
                    trabajo["progreso"] = min(100.0, descargado / total * 100)
                    trabajo["detalle"] = None
                else:
                    trabajo["progreso"] = None
                    trabajo["detalle"] = f"{descargado / 1048576:.1f} MiB"
            elif estado == "finished":
                trabajo["estado"] = "procesando"
                trabajo["progreso"] = 100.0
                trabajo["detalle"] = None
            if not trabajo["titulo"]:
                info = datos.get("info_dict") or {}
                trabajo["titulo"] = info.get("title") or ""
    return gancho


def vista_publica(t: dict) -> dict:
    """Versión segura del trabajo para enviar al navegador."""
    vista = {
        "id": t["id"],
        "url": t["url"],
        "estado": t["estado"],
        "titulo": t["titulo"] or None,
        "progreso": t["progreso"],
        "detalle": t["detalle"],
        "error": t["error"],
    }
    if t["estado"] == "listo" and t["archivo"] is not None:
        vista["nombre_archivo"] = t["nombre_archivo"]
        vista["descarga_url"] = f"/api/archivo/{t['id']}"
        vista["expira_en_seg"] = max(0, int(TTL_ARCHIVO_SEG - (ahora() - t["listo_ts"])))
    return vista


# ---------------------------------------------------------------------------
# Trabajos en segundo plano
# ---------------------------------------------------------------------------

def ejecutar_trabajo(id_trabajo: str) -> None:
    """Descarga un trabajo; la descarga espera su turno en el semáforo."""
    with bloqueo:
        t = trabajos.get(id_trabajo)
    if t is None:
        return
    with semaforo:
        with bloqueo:
            if t["estado"] != "en_cola":
                return
            t["estado"] = "descargando"
        try:
            with yt_dlp.YoutubeDL(construir_opciones(t)) as ydl:
                ydl.extract_info(t["url"], download=True)
            archivo = buscar_archivo_final(t)
            if archivo is None:
                raise RuntimeError("yt-dlp terminó sin generar ningún archivo.")
            with bloqueo:
                t["archivo"] = archivo
                t["nombre_archivo"] = archivo.name
                t["estado"] = "listo"
                t["listo_ts"] = ahora()
                t["terminado_ts"] = ahora()
                t["detalle"] = None
        except Exception as error:  # yt_dlp.utils.DownloadError incluido
            lineas = str(error).strip().splitlines()
            mensaje = lineas[0] if lineas else "error desconocido"
            with bloqueo:
                t["estado"] = "error"
                t["error"] = mensaje[:300]
                t["detalle"] = None
                t["terminado_ts"] = ahora()
            limpiar_carpeta(t)


def buscar_archivo_final(t: dict) -> Path | None:
    """Localiza el archivo producido (el más grande de la carpeta del trabajo)."""
    carpeta: Path = t["dir"]
    if not carpeta.is_dir():
        return None
    archivos = [a for a in carpeta.iterdir() if a.is_file()]
    if not archivos:
        return None
    return max(archivos, key=lambda a: a.stat().st_size)


def limpiar_carpeta(t: dict) -> None:
    try:
        if t["dir"].is_dir():
            shutil.rmtree(t["dir"], ignore_errors=True)
    except Exception:
        pass


def bucle_limpieza() -> None:
    """Borra archivos viejos y entradas terminadas para liberar memoria/disco."""
    while True:
        time.sleep(30)
        with bloqueo:
            for t in list(trabajos.values()):
                if t["estado"] == "listo" and ahora() - t["listo_ts"] > TTL_ARCHIVO_SEG:
                    limpiar_carpeta(t)
                    t["estado"] = "expirado"
                    t["archivo"] = None
                    t["terminado_ts"] = ahora()
                elif t["estado"] in ("descargado", "error", "expirado") \
                        and ahora() - t["terminado_ts"] > TTL_REGISTRO_SEG:
                    trabajos.pop(t["id"], None)


# ---------------------------------------------------------------------------
# Rutas de la API
# ---------------------------------------------------------------------------

class PeticionTrabajo(BaseModel):
    url: str
    modo: str = "video"        # "video" o "audio"
    calidad: str = "1080"      # 360 | 720 | 1080 | 2160 | mejor


@app.get("/api/config")
def configuracion() -> dict:
    """Configuración pública; sirve también de comprobación de salud."""
    return {
        "version_ytdlp": yt_dlp.version.__version__,
        "requiere_clave": bool(ACCESS_KEY),
        "descargas_simultaneas": MAX_SIMULTANEOS,
        "cola_maxima": MAX_EN_COLA,
    }


@app.post("/api/trabajo")
def crear_trabajo(
    peticion: PeticionTrabajo,
    x_clave: str | None = Header(default=None, alias="X-Clave"),
) -> dict:
    comprobar_clave(x_clave, None)

    url = peticion.url.strip()
    if not es_url_valida(url):
        raise HTTPException(status_code=400, detail="La dirección no es una URL válida.")
    modo = "audio" if peticion.modo == "audio" else "video"
    calidad = peticion.calidad.strip().lower()
    if modo == "video" and normalizar_calidad(calidad) is None:
        raise HTTPException(
            status_code=400,
            detail='calidad debe ser 360, 720, 1080, 2160 o "mejor".',
        )

    with bloqueo:
        activos = sum(1 for t in trabajos.values() if t["estado"] in ESTADOS_ACTIVOS or t["estado"] == "listo")
        if activos >= MAX_EN_COLA:
            raise HTTPException(
                status_code=429,
                detail="Hay demasiados trabajos en espera; prueba dentro de un rato.",
            )

    id_trabajo = uuid.uuid4().hex[:12]
    trabajo = {
        "id": id_trabajo,
        "url": url,
        "modo": modo,
        "calidad": calidad,
        "estado": "en_cola",
        "progreso": 0.0,
        "detalle": None,
        "titulo": "",
        "archivo": None,
        "nombre_archivo": None,
        "error": None,
        "listo_ts": 0.0,
        "terminado_ts": 0.0,
        "dir": DIR_DESCARGAS / id_trabajo,
    }
    with bloqueo:
        trabajos[id_trabajo] = trabajo
    threading.Thread(target=ejecutar_trabajo, args=(id_trabajo,), daemon=True).start()
    return {"id": id_trabajo}


@app.get("/api/estado")
def estado(
    ids: str = Query(default=""),
    x_clave: str | None = Header(default=None, alias="X-Clave"),
) -> dict:
    comprobar_clave(x_clave, None)
    pedidos = [i for i in ids.split(",") if i]
    resultado = []
    with bloqueo:
        for id_trabajo in pedidos:
            t = trabajos.get(id_trabajo)
            if t is not None:
                resultado.append(vista_publica(t))
    return {"trabajos": resultado}


@app.get("/api/archivo/{id_trabajo}")
def descargar_archivo(
    id_trabajo: str,
    clave: str | None = Query(default=None),
    x_clave: str | None = Header(default=None, alias="X-Clave"),
):
    comprobar_clave(x_clave, clave)
    with bloqueo:
        t = trabajos.get(id_trabajo)
        if t is None or t["estado"] != "listo" or t["archivo"] is None:
            raise HTTPException(
                status_code=404,
                detail="El archivo ya no está disponible (se borró tras descargarlo o expiró).",
            )
        archivo = t["archivo"]
        nombre = t["nombre_archivo"]
        t["estado"] = "descargado"
        t["archivo"] = None
        t["terminado_ts"] = ahora()

    # Al terminar de enviar el archivo se borra del servidor.
    tarea_final = BackgroundTask(borrar_tras_entregar, t)
    return FileResponse(
        path=str(archivo),
        filename=nombre,
        media_type="application/octet-stream",
        background=tarea_final,
    )


def borrar_tras_entregar(t: dict) -> None:
    limpiar_carpeta(t)


# ---------------------------------------------------------------------------
# Página y arranque
# ---------------------------------------------------------------------------

@app.get("/")
def pagina():
    return FileResponse(Path(__file__).parent / "static" / "index.html")


app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

threading.Thread(target=bucle_limpieza, daemon=True).start()


if __name__ == "__main__":
    import uvicorn

    puerto = int(os.environ.get("PORT", "3000"))
    uvicorn.run(app, host="0.0.0.0", port=puerto, workers=1)
