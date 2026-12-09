"""
generar_cotizacion.py

Este script se conecta a Airtable, trae los datos de una Cotización
completa (siguiendo sus referencias hacia Proyecto, Servicio y Lead),
y los deja listos para usar en una plantilla HTML.

CAPA 1 - Conexión: función obtener_registro(), que trae CUALQUIER
         registro de Airtable a partir del nombre de tabla + record_id.
CAPA 2 - Limpieza: funciones limpiar_*(), que transforman el JSON
         crudo de Airtable en diccionarios simples y fáciles de usar.
CAPA 3 - Orquestación: obtener_cotizacion_completa(), que sigue todas
         las referencias (Cotización -> Proyecto -> Servicio -> Lead)
         y junta todo en un solo diccionario.

Conceptos que se usan aquí:
- Variables de entorno (para no escribir el token directamente en el código)
- Llamadas HTTP a una API (usando la librería `requests`)
- JSON como formato de datos (la respuesta que da Airtable)
- DRY: una función genérica reutilizable en vez de repetir código
"""

import os
import re
import shutil
import subprocess
import sys
from datetime import datetime

import requests
import markdown as md_lib
from jinja2 import Environment, FileSystemLoader

# -----------------------------------------------------------------------
# CONFIGURACIÓN
# -----------------------------------------------------------------------
# NUNCA escribas el token directamente aquí en el código (recuerda: esto
# podría subirse a Git algún día sin querer). Lo leemos desde una variable
# de entorno, que configuramos aparte, fuera del código.

AIRTABLE_TOKEN = os.environ.get("AIRTABLE_TOKEN")
BASE_ID = "appMZtybr7r4mPOHr"  # el ID de tu Base "DEM Comercial" (ya lo tenías en tus URLs de Airtable)

# -----------------------------------------------------------------------
# PUBLICACIÓN EN GITHUB PAGES
# -----------------------------------------------------------------------
# GITHUB_PAGES_REPO_PATH: ruta LOCAL (en la compu que ejecuta el script)
#   a una copia ya clonada del repo que sirve GitHub Pages. Ej en Windows:
#   "C:\\Users\\Eduardo\\dem-cotizaciones"
# GITHUB_PAGES_BASE_URL: la URL pública que GitHub Pages le da a ese repo.
#   Ej: "https://demstudio.github.io/dem-cotizaciones"
# Ambas se configuran como variables de entorno, igual que AIRTABLE_TOKEN.
# Si no están configuradas, el script simplemente no intenta publicar
# (se queda con el archivo local en la carpeta 'salida').
GITHUB_PAGES_REPO_PATH = os.environ.get("GITHUB_PAGES_REPO_PATH")
GITHUB_PAGES_BASE_URL = os.environ.get("GITHUB_PAGES_BASE_URL")

# -----------------------------------------------------------------------
# SOCIOS: configuración fija, NO vive en Airtable.
# -----------------------------------------------------------------------
# Airtable solo guarda QUIÉN aprobó (un nombre corto, en el campo
# Aprobado_Por de Cotizaciones). Los datos completos de cada socio
# (cargo, rol, correo) viven aquí, una sola vez — así evitamos repetir
# esta información en cada cotización.
SOCIOS = {
    "Markos Concha": {
        "nombre_completo": "Markos Abraham Concha Quispe",
        "cargo": "Gerente General",
        "rol": "EDGE Expert & Auditor · LEED Green Associate",
        "correo": "mconcha@demstudio3.com",
    },
    "Diego Salinas": {
        "nombre_completo": "Diego Paul Salinas Sánchez",
        "cargo": "Gerente Comercial",
        "rol": "Arquitecto",
        "correo": "proyectos@demstudio3.com",
    },
    "Eduardo Becerril": {
        "nombre_completo": "Eduardo Martín Becerril Cotera",
        "cargo": "Gerente de Operaciones",
        "rol": "Arquitecto",
        "correo": "ebecerril@demstudio3.com",
    },
}


def obtener_socio(nombre_corto: str) -> dict:
    """
    Busca los datos completos de un socio a partir del nombre corto
    que viene del campo Aprobado_Por de Airtable. Si por algún motivo
    ese nombre no coincide con ninguno (typo, o cotización aún sin
    aprobar), devuelve un socio "vacío" en vez de romper el script.
    """
    # Airtable guarda el nombre completo ("Eduardo Becerril Cotera"),
    # pero SOCIOS usa el nombre corto ("Eduardo Becerril"): comparamos
    # por prefijo para que ambos coincidan.
    for clave, datos in SOCIOS.items():
        if nombre_corto and nombre_corto.startswith(clave):
            return datos
    return SOCIOS.get(nombre_corto, {
        "nombre_completo": None,
        "cargo": None,
        "rol": None,
        "correo": None,
    })


def obtener_registro(nombre_tabla: str, record_id: str) -> dict:
    """
    Trae los datos de UN registro específico de CUALQUIER tabla de tu
    Base de Airtable (Cotizaciones, Proyectos, Servicios, Leads...).

    Antes teníamos una función 'obtener_cotizacion' que solo servía
    para la tabla Cotizaciones. Como íbamos a necesitar prácticamente
    la misma lógica para Proyectos, Servicios y Leads, la convertimos
    en una función genérica que recibe el nombre de tabla como
    parámetro. Esto sigue un principio llamado "DRY" (Don't Repeat
    Yourself): si vas a escribir el mismo código varias veces, es
    señal de que debería ser una sola función reutilizable.
    """
    url = f"https://api.airtable.com/v0/{BASE_ID}/{nombre_tabla}/{record_id}"

    headers = {
        "Authorization": f"Bearer {AIRTABLE_TOKEN}"
    }

    respuesta = requests.get(url, headers=headers)
    respuesta.raise_for_status()

    return respuesta.json()


# -----------------------------------------------------------------------
# CAPA 2: Limpieza de datos
# -----------------------------------------------------------------------
# El JSON crudo que devuelve Airtable tiene 3 "molestias" para trabajar:
#   1. Todo vive dentro de una capa extra llamada 'fields'
#   2. Los campos Lookup vienen como listas de un solo elemento: [2400]
#   3. Los nombres de campo tienen texto extra: 'Area (from Proyectos)'
#
# Esta función arma un diccionario limpio y simple, con nombres cortos
# y valores ya "desempaquetados", listos para usar en cualquier parte
# del resto del script (o en la futura plantilla HTML).


def _primer_valor(lista_o_valor):
    """
    Función auxiliar (el guion bajo '_' al inicio del nombre es una
    convención de Python para decir "esto es de uso interno, no lo
    llames directamente desde fuera de este archivo").

    Los campos Lookup de Airtable llegan como listas, ej: [2400] o
    ['Media 1.1']. Esta función revisa: si lo que recibió es una
    lista, devuelve solo su primer elemento. Si no es una lista
    (ya viene como valor simple, como Precio_Sugerido), lo devuelve
    tal cual, sin tocar nada.

    Esto evita tener que escribir "[0]" a mano en cada campo Lookup,
    y evita que el script se rompa si algún día ese campo cambia de
    forma en Airtable.
    """
    if isinstance(lista_o_valor, list):
        if len(lista_o_valor) == 0:
            return None  # la lista vino vacía (el campo no tenía dato)
        return lista_o_valor[0]
    return lista_o_valor


def limpiar_cotizacion(datos_crudos: dict) -> dict:
    """
    Recibe el JSON crudo de UNA Cotización, y entrega un diccionario
    simple con solo los campos que realmente vamos a usar en el
    documento final.
    """
    campos = datos_crudos.get("fields", {})

    cotizacion_limpia = {
        "id": datos_crudos.get("id"),
        "codigo": campos.get("Name"),
        "area": _primer_valor(campos.get("Area (from Proyectos)")),
        "precio_sugerido": campos.get("Precio_Sugerido"),
        "precio_final": campos.get("Precio_Final"),
        "aprobado_por": campos.get("Aprobado_por") or campos.get("Aprobado_Por"),
        "meta_esperada": campos.get("Meta Esperada"),
        # 'estado' no se muestra en el documento, pero lo guardamos
        # para poder validar más adelante que la cotización ya haya
        # sido aprobada antes de generar el HTML final.
        "estado": campos.get("Estado"),
        # Estos dos siguen siendo IDs de referencia. Los usamos abajo
        # para "seguir el hilo" y traer los datos completos del
        # Proyecto y del Servicio vinculados a esta cotización.
        "id_proyecto": _primer_valor(campos.get("Proyectos")),
        "id_servicio": _primer_valor(campos.get("Servicios")),
    }

    return cotizacion_limpia


def limpiar_proyecto(datos_crudos: dict) -> dict:
    """
    Recibe el JSON crudo de UN Proyecto, y entrega los campos que
    necesitamos para el cajetín técnico del documento.

    NOTA: verifica que 'Tipo', 'Niveles' y 'Meta_Esperada' coincidan
    exactamente con los nombres reales de tus columnas en Airtable —
    si algo viene en None sin motivo aparente, ese es el primer lugar
    a revisar (recuerda el caso de 'Nombre' vs 'Nombre_Empresa').
    """
    campos = datos_crudos.get("fields", {})

    return {
        "nombre": campos.get("Nombre"),
        "area": campos.get("Area"),
        "tipologia": campos.get("Tipologia"),
        "ubicacion": campos.get("Ubicacion"),
        "niveles": campos.get("Niveles"),
    }


def limpiar_servicio(datos_crudos: dict) -> dict:
    """
    Recibe el JSON crudo de UN Servicio, y entrega los campos que
    vamos a mostrar en el documento. 'tipo' decide si se muestra el
    bloque de ficha técnica + métricas de sostenibilidad (solo aplica
    a servicios de Sostenibilidad, no a Arquitectura e Ingeniería).
    """
    campos = datos_crudos.get("fields", {})

    return {
        "nombre": campos.get("Nombre"),
        "tipo": campos.get("Tipo"),
        "alcance": campos.get("Alcance"),
        "consideraciones_generales": campos.get("Consideraciones_Generales"),
        "condiciones_servicio": campos.get("Condiciones_Servicio"),
        "forma_de_pago": campos.get("Forma_De_Pago"),
        "plazo_estimado": campos.get("Plazo_Estimado"),
    }


def limpiar_lead(datos_crudos: dict) -> dict:
    """
    Recibe el JSON crudo de UN Lead, y entrega nombre, contacto y
    correo. El teléfono no se incluye porque no se usa en el
    documento de cotización.
    """
    campos = datos_crudos.get("fields", {})

    return {
        "nombre": campos.get("Nombre_Empresa"),
        "contacto": campos.get("Nombre_Contacto"),
        "correo": campos.get("Correo"),
    }


def obtener_cotizacion_completa(record_id_cotizacion: str) -> dict:
    """
    CAPA 3: Esta es la función "orquestadora" — la que junta todo.

    El proceso completo es:
      1. Trae la Cotización (que solo tiene IDs de referencia hacia
         Proyecto y Servicio, no sus datos completos)
      2. Con el id_proyecto que sacamos de ahí, trae el Proyecto
      3. Con el id_servicio, trae el Servicio
      4. El Lead no está vinculado directo en Cotizaciones, sino a
         través de Proyecto -> Lead. Por eso primero necesitamos el
         Proyecto crudo (no el limpio) para sacar su id_lead.
      5. Junta todo en un solo diccionario, lista para pasar a la
         plantilla HTML en la próxima capa.
    """
    # Paso 1: Cotización
    cotizacion_cruda = obtener_registro("Cotizaciones", record_id_cotizacion)
    cotizacion = limpiar_cotizacion(cotizacion_cruda)

    # Paso 2: Proyecto (seguimos la referencia id_proyecto)
    proyecto_crudo = obtener_registro("Proyectos", cotizacion["id_proyecto"])
    proyecto = limpiar_proyecto(proyecto_crudo)

    # Paso 3: Servicio (seguimos la referencia id_servicio)
    servicio_crudo = obtener_registro("Servicios", cotizacion["id_servicio"])
    servicio = limpiar_servicio(servicio_crudo)

    # Paso 4: Lead (el proyecto crudo tiene el campo 'Lead', que es
    # otra referencia más que hay que seguir)
    campos_proyecto = proyecto_crudo.get("fields", {})
    id_lead = _primer_valor(campos_proyecto.get("Lead"))
    lead_crudo = obtener_registro("Leads", id_lead)
    lead = limpiar_lead(lead_crudo)

    # Paso 5: resolvemos los datos completos del socio que aprobó,
    # a partir del nombre corto guardado en Airtable
    socio = obtener_socio(cotizacion["aprobado_por"])

    # Paso 6: juntamos todo en un solo diccionario ordenado
    return {
        "cotizacion": cotizacion,
        "proyecto": proyecto,
        "servicio": servicio,
        "lead": lead,
        "socio": socio,
    }


# -----------------------------------------------------------------------
# CAPA 4a: Parseo de textos crudos de Airtable a datos estructurados
# -----------------------------------------------------------------------
# Los campos 'Alcance', 'Forma_De_Pago' y 'Plazo_Estimado' viven en
# Airtable como texto simple (Long Text), siguiendo convenciones que
# definimos nosotros mismos:
#   - Alcance: Markdown, con '## Título' separando cada fase
#   - Forma_De_Pago / Plazo_Estimado: una línea por fila, formato
#     "Descripción:Valor"
# Estas funciones convierten ese texto crudo en listas/HTML ya listos
# para que Jinja2 los recorra con {% for %} dentro de la plantilla.


def _preparar_markdown(texto: str) -> str:
    """
    El formato Markdown estándar exige una línea en blanco antes de
    que empiece una lista con '- ', o si no, la trata como texto
    plano continuado. Para que sea más fácil escribir en Airtable
    (sin tener que acordarse de dejar esa línea en blanco), esta
    función la inserta automáticamente antes de convertir a HTML.
    """
    lineas = texto.split("\n")
    resultado = []
    for i, linea in enumerate(lineas):
        es_bullet = linea.strip().startswith("- ")
        anterior_es_bullet_o_vacia = (
            i == 0 or lineas[i - 1].strip() == "" or lineas[i - 1].strip().startswith("- ")
        )
        if es_bullet and not anterior_es_bullet_o_vacia:
            resultado.append("")  # inserta la línea en blanco que faltaba
        resultado.append(linea)
    return "\n".join(resultado)


def parsear_alcance_en_fases(texto: str) -> list:
    """
    Divide el texto de Alcance en fases, usando '## ' como separador
    de cada título de fase (sintaxis Markdown de encabezado nivel 2).
    Cada fase queda como un diccionario {titulo, cuerpo_html}, con el
    cuerpo ya convertido de Markdown a HTML (para los bullets '- ...').
    """
    if not texto:
        return []

    # re.split con un patrón que reconoce '## ' al inicio de una línea
    bloques = re.split(r"(?m)^##\s+", texto)

    fases = []
    for bloque in bloques:
        bloque = bloque.strip()
        if not bloque:
            continue
        lineas = bloque.split("\n", 1)
        titulo = lineas[0].strip()
        cuerpo_md = lineas[1] if len(lineas) > 1 else ""
        cuerpo_html = md_lib.markdown(_preparar_markdown(cuerpo_md.strip()))
        fases.append({"titulo": titulo, "cuerpo_html": cuerpo_html})

    return fases


def parsear_markdown_simple(texto: str) -> str:
    """
    Convierte un bloque de Markdown "plano" (sin fases, solo texto y
    bullets) directamente a HTML. Se usa para Consideraciones_Generales
    y Condiciones_Servicio, que son listas simples, no secuencias.
    """
    if not texto:
        return ""
    return md_lib.markdown(_preparar_markdown(texto.strip()))


def parsear_forma_de_pago(texto: str, precio_final) -> list:
    """
    Convierte el texto 'Descripción:Porcentaje' (una línea por hito)
    en una lista de hitos, ya con el monto real calculado
    (porcentaje x precio_final).
    """
    if not texto or not precio_final:
        return []

    hitos = []
    for i, linea in enumerate(texto.strip().split("\n"), start=1):
        linea = linea.strip()
        if not linea or ":" not in linea:
            continue
        descripcion, porcentaje_texto = linea.rsplit(":", 1)
        try:
            porcentaje = float(porcentaje_texto.strip())
        except ValueError:
            continue  # línea mal escrita en Airtable; la saltamos sin romper el script
        monto = round(precio_final * porcentaje / 100, 2)
        hitos.append({
            "numero": i,
            "descripcion": descripcion.strip(),
            "porcentaje": porcentaje,
            "monto": monto,
        })
    return hitos


def parsear_plazos(texto: str) -> list:
    """
    Convierte el texto 'Etapa:Duración' (una línea por etapa) en una
    lista de filas para la sección de Plazos.
    """
    if not texto:
        return []

    plazos = []
    for linea in texto.strip().split("\n"):
        linea = linea.strip()
        if not linea or ":" not in linea:
            continue
        etapa, duracion = linea.split(":", 1)
        plazos.append({"etapa": etapa.strip(), "duracion": duracion.strip()})
    return plazos


def fecha_actual_es() -> str:
    """Devuelve la fecha de hoy en formato '27 de abril de 2026'."""
    meses = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
              "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
    hoy = datetime.now()
    return f"{hoy.day} de {meses[hoy.month - 1]} de {hoy.year}"


# -----------------------------------------------------------------------
# CAPA 4b: Preparar el contexto completo para la plantilla
# -----------------------------------------------------------------------


def preparar_contexto(datos: dict) -> dict:
    """
    Toma el diccionario que arma obtener_cotizacion_completa() y lo
    combina con todos los datos ya parseados (fases, hitos, plazos,
    HTML de consideraciones/condiciones) en un solo diccionario listo
    para pasarle directo a Jinja2.
    """
    cotizacion = datos["cotizacion"]
    proyecto = datos["proyecto"]
    servicio = datos["servicio"]
    lead = datos["lead"]
    socio = datos["socio"]

    # El precio a mostrar es el Final si ya fue aprobado; si todavía
    # no, mostramos el Sugerido (útil para revisar el documento antes
    # de la aprobación del socio).
    precio_mostrado = cotizacion.get("precio_final") or cotizacion.get("precio_sugerido")

    return {
        "cotizacion": cotizacion,
        "proyecto": proyecto,
        "servicio": servicio,
        "lead": lead,
        "socio": socio,
        "fecha": fecha_actual_es(),
        "precio_mostrado": precio_mostrado,
        "alcance_fases": parsear_alcance_en_fases(servicio.get("alcance")),
        "consideraciones_html": parsear_markdown_simple(servicio.get("consideraciones_generales")),
        "condiciones_html": parsear_markdown_simple(servicio.get("condiciones_servicio")),
        "hitos_pago": parsear_forma_de_pago(servicio.get("forma_de_pago"), precio_mostrado),
        "plazos": parsear_plazos(servicio.get("plazo_estimado")),
        # Esto decide si la plantilla muestra el cajetín técnico y las
        # métricas de sostenibilidad (solo aplica a servicios EDGE/BMV/etc,
        # no a Arquitectura e Ingeniería).
        "es_sostenibilidad": servicio.get("tipo") == "Sostenibilidad",
    }


# -----------------------------------------------------------------------
# CAPA 5: Renderizar el HTML final y guardarlo como archivo
# -----------------------------------------------------------------------


def renderizar_html(record_id_cotizacion: str) -> tuple:
    """
    Junta todo el proceso: trae los datos de Airtable, los prepara,
    y los combina con la plantilla Jinja2 para producir el HTML final.

    Devuelve (html_final, codigo_cotizacion) — el código lo usamos
    después para nombrar el archivo.
    """
    datos = obtener_cotizacion_completa(record_id_cotizacion)
    contexto = preparar_contexto(datos)

    # Construimos la ruta a 'plantillas/' a partir de la ubicación real
    # de ESTE archivo (__file__), no de la carpeta desde donde se
    # ejecuta el comando. Esto es más robusto: el script funciona
    # igual sin importar si lo corres desde 'scripts/' o desde
    # cualquier otra carpeta — a diferencia de una ruta relativa como
    # '../plantillas', que se rompe si cambias desde dónde lo llamas.
    carpeta_del_script = os.path.dirname(os.path.abspath(__file__))
    carpeta_plantillas = os.path.join(carpeta_del_script, "..", "plantillas")

    env = Environment(loader=FileSystemLoader(searchpath=carpeta_plantillas))
    plantilla = env.get_template("cotizacion.html")

    html_final = plantilla.render(**contexto)
    codigo = contexto["cotizacion"]["codigo"]

    return html_final, codigo


def guardar_html(html: str, codigo_cotizacion: str, carpeta_salida: str = None) -> str:
    """
    Guarda el HTML final como archivo, nombrado con el código de la
    cotización (ej: COT_021_01.html). Crea la carpeta de salida si
    todavía no existe. Igual que en renderizar_html(), anclamos la
    ruta a la ubicación del script, no al directorio de ejecución.
    """
    if carpeta_salida is None:
        carpeta_del_script = os.path.dirname(os.path.abspath(__file__))
        carpeta_salida = os.path.join(carpeta_del_script, "..", "salida")

    os.makedirs(carpeta_salida, exist_ok=True)
    ruta_archivo = os.path.join(carpeta_salida, f"{codigo_cotizacion}.html")

    with open(ruta_archivo, "w", encoding="utf-8") as f:
        f.write(html)

    return ruta_archivo


# -----------------------------------------------------------------------
# CAPA 6: Publicar el HTML en GitHub Pages (enlace público para el cliente)
# -----------------------------------------------------------------------
# Esta capa es OPCIONAL: si no configuraste GITHUB_PAGES_REPO_PATH y
# GITHUB_PAGES_BASE_URL, publicar_en_github_pages() simplemente avisa y
# no hace nada — el resto del script sigue funcionando igual que antes.
#
# Lo que hace cuando SÍ está configurada:
#   1. Copia el HTML generado dentro de la carpeta 'docs/' de tu repo
#      de GitHub (esa es la carpeta que GitHub Pages sirve como sitio web).
#   2. Hace 'git add', 'git commit' y 'git push' de ese único archivo.
#   3. Arma y devuelve la URL pública final, ej:
#      https://demstudio.github.io/dem-cotizaciones/COT_021_01.html
#
# Requisito único (una sola vez, no cada vez que corres el script):
# que GITHUB_PAGES_REPO_PATH ya sea un repo clonado en tu compu, con
# GitHub Pages activado sirviendo su carpeta 'docs/', y que 'git' pueda
# hacer push sin pedirte usuario/clave cada vez (con tu sesión de Git
# para Windows ya configurada, esto normalmente ya funciona solo).


def publicar_en_github_pages(ruta_archivo_local: str, codigo_cotizacion: str):
    """
    Copia el HTML generado al repo de GitHub Pages y lo publica.
    Devuelve la URL pública (string), o None si la publicación no
    está configurada o algo falló (en cuyo caso el script AVISA pero
    no rompe — el archivo local generado sigue estando disponible).
    """
    if not GITHUB_PAGES_REPO_PATH or not GITHUB_PAGES_BASE_URL:
        print(
            "Aviso: publicación en GitHub Pages no configurada "
            "(faltan GITHUB_PAGES_REPO_PATH / GITHUB_PAGES_BASE_URL). "
            "El archivo se quedó solo local."
        )
        return None

    carpeta_docs = os.path.join(GITHUB_PAGES_REPO_PATH, "docs")
    os.makedirs(carpeta_docs, exist_ok=True)

    nombre_archivo = f"{codigo_cotizacion}.html"
    ruta_destino = os.path.join(carpeta_docs, nombre_archivo)
    shutil.copyfile(ruta_archivo_local, ruta_destino)

    try:
        subprocess.run(
            ["git", "add", os.path.join("docs", nombre_archivo)],
            cwd=GITHUB_PAGES_REPO_PATH, check=True,
        )
        subprocess.run(
            ["git", "commit", "-m", f"Cotización {codigo_cotizacion}"],
            cwd=GITHUB_PAGES_REPO_PATH, check=True,
        )
        subprocess.run(
            ["git", "push"],
            cwd=GITHUB_PAGES_REPO_PATH, check=True,
        )
    except subprocess.CalledProcessError as error:
        # Si no había nada nuevo que commitear (ej. volviste a generar la
        # misma cotización sin cambios), 'git commit' devuelve error pero
        # no es grave — el archivo ya está en el repo de todas formas.
        print(f"Aviso de git (puede ser normal si no hubo cambios): {error}")

    return f"{GITHUB_PAGES_BASE_URL.rstrip('/')}/{nombre_archivo}"


if __name__ == "__main__":
    # Este bloque solo corre cuando ejecutas el script directamente
    # (no cuando lo importas desde otro archivo más adelante).

    # El record_id llega como argumento:  python generar_cotizacion.py recXXXXXXXXXXXXXX
    # (así lo usa el workflow de GitHub Actions). Si no pasas ninguno,
    # usa el de prueba de abajo.
    record_id_prueba = sys.argv[1].strip() if len(sys.argv) > 1 else "recFL97IDNVcjUwvY"

    if not re.fullmatch(r"rec[A-Za-z0-9]{14}", record_id_prueba):
        sys.exit(f"record_id inválido: {record_id_prueba!r} (debe verse como recXXXXXXXXXXXXXX)")

    html_final, codigo = renderizar_html(record_id_prueba)
    ruta = guardar_html(html_final, codigo)
    print(f"Cotización generada exitosamente: {ruta}")

    url_publica = publicar_en_github_pages(ruta, codigo)
    if url_publica:
        print(f"Publicada en: {url_publica}")
