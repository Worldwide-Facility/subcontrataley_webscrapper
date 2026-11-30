"""
Carga masiva: ingreso de trabajadores (Crear trabajadores → Subir plantilla).

Patrón:
  login → Carga Masiva → Crear trabajadores → Subir Plantilla
  → subir Excel → Validar → Realizar Carga Masiva → esperar fin.

Uso:
  python run_flujo.py ingreso_trabajadores
"""

from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path

from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from browser import (
    click_clave_si_existe,
    click_mutante,
    click_xpath,
    dry_run,
    enviar_archivos,
    screenshot,
    xpk,
)
from config import DOWNLOAD_DIR
from flows.llegar_a_plantillas import hacer_login
from xpaths import xpath_pendiente

logger = logging.getLogger(__name__)

NOMBRE = "Ingreso trabajadores (crear / subir plantilla)"

PASOS_NAV: list[str] = [
    "ingreso.crear_trabajadores",
    "ingreso.subir_plantilla",
]

# Segundos máximos esperando fin de "Realizar Carga Masiva"
CARGA_TIMEOUT = int(os.getenv("INGRESO_CARGA_TIMEOUT", "3600"))
# Estabilización del contador (mismo criterio que cmsd Documentos Agregados).
CARGA_ESTABLE_S = float(os.getenv("INGRESO_CARGA_ESTABLE_S", "15"))
CARGA_LOG_CADA_S = float(os.getenv("INGRESO_CARGA_LOG_CADA_S", "30"))


def _resolver_plantilla(path: Path | None = None) -> Path:
    if path is not None:
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(p)
        return p
    root = DOWNLOAD_DIR / "staging_trabajadores"
    candidatos = sorted(
        [
            p
            for p in root.glob("*/plantilla_ingreso_trabajadores*.xlsx")
            if not p.name.startswith("~$")
        ],
        key=lambda x: x.stat().st_mtime,
        reverse=True,
    )
    if not candidatos:
        raise FileNotFoundError(
            f"No hay plantilla_ingreso_trabajadores*.xlsx en {root}. "
            "Corré el pipeline o: python rellenar_plantilla_trabajadores.py"
        )
    return candidatos[0]


def _click_carga_masiva(driver, wait) -> None:
    logger.info("Nav Carga Masiva (nav.paso_1)")
    click_xpath(driver, wait, xpk(driver, "nav.paso_1"))
    time.sleep(1)
    screenshot(driver, "ingreso_carga_masiva.png")


def _navegar_pasos(driver, wait) -> str | None:
    for key in PASOS_NAV:
        if xpath_pendiente(key):
            logger.warning(
                "XPath pendiente: '%s'.\n"
                "  flujo: ingreso_trabajadores\n"
                "  paso: %s\n"
                "  xpath: /html/body/...",
                key,
                key,
            )
            screenshot(driver, f"pendiente_{key.replace('.', '_')}.png")
            return key
        logger.info("Click: %s", key)
        click_xpath(driver, wait, xpk(driver, key))
        time.sleep(1.2)
        screenshot(driver, f"{key.replace('.', '_')}.png")
    return None


def _validacion_ok(driver) -> bool:
    try:
        body = driver.find_element(By.TAG_NAME, "body").text or ""
    except Exception:
        return False
    b = body.lower()
    if "cantidad de errores encontrados: 0" in b:
        return True
    if "plantilla subida se encuentra correcta" in b:
        return True
    return False


def _texto_validacion_portal(driver, *, max_chars: int = 2000) -> str:
    """Texto visible de la página de validación, recortado para Cloud Logging."""
    try:
        body = driver.find_element(By.TAG_NAME, "body").text or ""
    except Exception as exc:
        return f"(no se pudo leer body: {exc})"
    texto = re.sub(r"[ \t]+\n", "\n", body).strip()
    texto = re.sub(r"\n{3,}", "\n\n", texto)
    if len(texto) > max_chars:
        return texto[:max_chars] + f"… [truncado, total={len(texto)} chars]"
    return texto


def _filas_desde_xlsx_errores(path: Path, *, max_filas: int = 50) -> list[str]:
    """Serializa filas de un Excel/CSV de errores del portal (best-effort)."""
    out: list[str] = []
    try:
        from openpyxl import load_workbook

        wb = load_workbook(path, data_only=True, read_only=True)
        ws = wb.active
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i >= max_filas:
                out.append(f"… (+filas omitidas, límite={max_filas})")
                break
            vals = ["" if c is None else str(c).strip() for c in row]
            if not any(vals):
                continue
            out.append(" | ".join(vals))
        wb.close()
        return out
    except Exception:
        pass
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        for i, line in enumerate(text.splitlines()):
            if i >= max_filas:
                out.append(f"… (+filas omitidas, límite={max_filas})")
                break
            if line.strip():
                out.append(line.strip())
        return out
    except Exception as exc:
        return [f"(no se pudo leer archivo de errores {path.name}: {exc})"]


def _buscar_y_loguear_archivo_errores(driver) -> None:
    """
    Si el portal ofrece un link/archivo de errores post-validación, intenta
    descargarlo y loguear sus filas (diagnóstico en Cloud Logging).
    """
    from config import DOWNLOAD_DIR

    candidatos_xpath = [
        "//a[contains(translate(., 'ERRORES', 'errores'), 'error')]",
        "//a[contains(translate(@href, 'ERRORES', 'errores'), 'error')]",
        "//a[contains(@href, '.xlsx') or contains(@href, '.xls') or contains(@href, '.csv')]",
        "//*[contains(@id,'error') or contains(@class,'error')]//a",
        "//button[contains(translate(., 'ERRORES', 'errores'), 'error')]",
    ]
    before = {p.resolve() for p in DOWNLOAD_DIR.glob("*") if p.is_file()}
    clicked = False
    for xp in candidatos_xpath:
        try:
            els = driver.find_elements(By.XPATH, xp)
        except Exception:
            continue
        for el in els:
            try:
                texto = (el.text or el.get_attribute("href") or "").strip()
                if not texto:
                    continue
                # Evitar el botón de validar / carga masiva
                low = texto.lower()
                if "validar" in low or "carga masiva" in low:
                    continue
                logger.info("Intentando descargar archivo/listado de errores: %s", texto[:200])
                el.click()
                clicked = True
                time.sleep(2.5)
                break
            except Exception:
                continue
        if clicked:
            break
    if not clicked:
        # Tablas de error embebidas en la página
        try:
            tables = driver.find_elements(By.XPATH, "//table")
            for ti, table in enumerate(tables[:3]):
                rows = table.find_elements(By.XPATH, ".//tr")
                if len(rows) < 2:
                    continue
                logger.error(
                    "Tabla portal (#%s) posible listado de errores (%s filas):",
                    ti,
                    len(rows),
                )
                for ri, tr in enumerate(rows[:40]):
                    cells = [
                        c.text.strip()
                        for c in tr.find_elements(By.XPATH, "./th|./td")
                    ]
                    if any(cells):
                        logger.error("  fila %s: %s", ri, " | ".join(cells)[:500])
        except Exception as exc:
            logger.info("Sin tabla/archivo de errores parseable: %s", exc)
        return

    after = [
        p
        for p in DOWNLOAD_DIR.glob("*")
        if p.is_file() and p.resolve() not in before
    ]
    after.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    if not after:
        logger.warning(
            "Se hizo click en link de errores pero no apareció archivo nuevo en %s",
            DOWNLOAD_DIR,
        )
        return
    path = after[0]
    logger.error("Archivo de errores del portal: %s", path.name)
    for linea in _filas_desde_xlsx_errores(path):
        logger.error("  error_row: %s", linea[:500])


def loguear_errores_validacion(driver) -> str:
    """
    Loguea el texto de error de validación del portal y, si existe, el
    archivo/listado de errores. Devuelve el texto recortado (para el raise).
    """
    texto = _texto_validacion_portal(driver)
    logger.error(
        "Validación portal con errores — texto página (%s chars):\n%s",
        len(texto),
        texto,
    )
    try:
        _buscar_y_loguear_archivo_errores(driver)
    except Exception as exc:
        logger.warning("No se pudo extraer archivo/listado de errores: %s", exc)
    return texto


def _aceptar_alerta_si_hay(driver) -> str | None:
    try:
        alert = driver.switch_to.alert
        texto = alert.text
        logger.warning("Alerta del portal: %s", texto)
        alert.accept()
        time.sleep(0.5)
        return texto
    except Exception:
        return None


def _parse_progreso_carga(body: str) -> dict[str, int | str | None]:
    """Extrae % y conteos de la pantalla 3.- CARGA MASIVA."""
    out: dict[str, int | str | None] = {
        "pct": None,
        "agregados": None,
        "total": None,
    }
    m = re.search(r"(\d+)\s*%", body)
    if m:
        out["pct"] = int(m.group(1))
    m = re.search(
        r"Trabajadores\s+Agregados\s*:?\s*(\d+)", body, flags=re.I
    )
    if m:
        out["agregados"] = int(m.group(1))
    m = re.search(r"\bTotal\s*:?\s*(\d+)", body, flags=re.I)
    if m:
        out["total"] = int(m.group(1))
    return out


def _mensaje_carga_en_curso(body: str) -> bool:
    return bool(
        re.search(
            r"se\s+est[aá]\s+realizando\s+la\s+carga\s+masiva",
            body or "",
            flags=re.I,
        )
    )


def _carga_masiva_terminada(driver) -> bool:
    """
    True si hay señal de fin ('Trabajadores Agregados' o mensaje de fin) Y
    ya no está el aviso 'Se esta realizando la carga masiva'.
    No depende de pct==100: la barra del portal puede no llegar a 100% (bug).
    La estabilización del contador la hace esperar_carga_masiva.
    """
    try:
        body = driver.find_element(By.TAG_NAME, "body").text or ""
    except Exception:
        return False
    if _mensaje_carga_en_curso(body):
        return False
    b = body.lower()
    prog = _parse_progreso_carga(body)
    # Criterio principal (análogo a 'Documentos Agregados' en cmsd_*).
    if prog["agregados"] is not None:
        return True
    if re.search(r"trabajadores\s+agregados", b, flags=re.I):
        return True
    for frag in (
        "carga masiva finalizada",
        "carga finalizada",
        "proceso finalizado",
        "se realizó la carga",
        "se realizo la carga",
        "carga realizada con éxito",
        "carga realizada con exito",
    ):
        if frag in b:
            return True
    return False


def esperar_carga_masiva(
    driver,
    *,
    timeout: float | None = None,
    esperado: int | None = None,
    estable_s: float | None = None,
) -> bool:
    """
    Espera fin real de 'Realizar Carga Masiva' (Trabajadores Agregados).
    No corta en la primera aparición del contador: exige que desaparezca el
    mensaje en curso y que el contador alcance `esperado` o se estabilice.
    """
    from espera_carga import (
        EstadoEsperaPostCarga,
        LecturaPostCarga,
        avanzar_espera_post_carga,
    )

    limite = float(timeout if timeout is not None else CARGA_TIMEOUT)
    est_s = float(CARGA_ESTABLE_S if estable_s is None else estable_s)
    log_s = float(CARGA_LOG_CADA_S)
    t0 = time.time()
    ultimo_log = 0.0
    estado = EstadoEsperaPostCarga()
    while time.time() - t0 < limite:
        _aceptar_alerta_si_hay(driver)
        try:
            body = driver.find_element(By.TAG_NAME, "body").text or ""
        except Exception:
            body = ""
        prog = _parse_progreso_carga(body)
        lectura = LecturaPostCarga(
            agregados=prog.get("agregados"),
            subidos=prog.get("total"),
            errores=0,
            en_curso=_mensaje_carga_en_curso(body),
            texto=body,
        )
        # Si no hay contador numérico pero ya hay mensaje de fin, simular
        # agregados=esperado (o 1) para poder estabilizar.
        if lectura.agregados is None and _carga_masiva_terminada(driver):
            lectura = LecturaPostCarga(
                agregados=esperado if esperado is not None else 1,
                en_curso=False,
                texto=body,
            )
        ahora = time.time()
        decision = avanzar_espera_post_carga(
            lectura, estado, ahora=ahora, esperado=esperado, estable_s=est_s
        )
        estado = decision.estado
        if ahora - ultimo_log >= log_s or decision.terminado:
            logger.info(
                "Carga masiva ingreso… agregados=%s esperado=%s en_curso=%s "
                "motivo=%s (%.0fs)",
                lectura.agregados,
                esperado,
                lectura.en_curso,
                decision.motivo,
                ahora - t0,
            )
            ultimo_log = ahora
        if decision.terminado:
            if decision.ok:
                screenshot(driver, "ingreso_carga_masiva_ok.png")
                logger.info("Carga masiva terminada (%.0fs).", ahora - t0)
                return True
            screenshot(driver, "ingreso_carga_masiva_incompleta.png")
            logger.error(
                "Carga masiva incompleta: agregados=%s < esperado=%s (%.0fs)",
                lectura.agregados,
                esperado,
                ahora - t0,
            )
            return False
        time.sleep(2)
    screenshot(driver, "ingreso_carga_masiva_timeout.png")
    logger.warning("Timeout esperando fin de carga masiva (%.0fs).", limite)
    return False


def ejecutar(
    driver,
    wait,
    *,
    plantilla: Path | None = None,
    pausa_exploracion: float = 180,
    ya_logueado: bool = False,
) -> Path | None:
    """
    Login → Crear trabajadores → Subir → Validar → Realizar Carga Masiva.

    Returns:
        Path del Excel subido, o None si faltan XPaths (exploración).
    Raises:
        RuntimeError: validación con errores.
        TimeoutError: no apareció fin de carga masiva a tiempo.
    """
    excel = _resolver_plantilla(plantilla)
    logger.info("Plantilla a cargar: %s", excel)

    if not ya_logueado:
        hacer_login(driver, wait)
        screenshot(driver, "ingreso_post_login.png")
        _click_carga_masiva(driver, wait)
    else:
        # Pipeline reusa sesión: volver a hub Cargas Masivas
        if click_clave_si_existe(driver, wait, "nav.paso_1", timeout=3):
            time.sleep(1)

    pendiente = _navegar_pasos(driver, wait)
    if pendiente is not None:
        logger.info(
            "Navegador abierto ~%.0fs para capturar '%s'.",
            pausa_exploracion,
            pendiente,
        )
        time.sleep(pausa_exploracion)
        return None

    if xpath_pendiente("ingreso.input_excel"):
        logger.warning("XPath pendiente: 'ingreso.input_excel'.")
        screenshot(driver, "pendiente_ingreso_input_excel.png")
        time.sleep(pausa_exploracion)
        return None

    logger.info("Subiendo Excel a la zona de carga…")
    enviar_archivos(driver, wait, "ingreso.input_excel", [excel])
    time.sleep(1.5)
    _aceptar_alerta_si_hay(driver)
    screenshot(driver, "ingreso_excel_cargado.png")

    if xpath_pendiente("ingreso.btn_enviar"):
        logger.warning("XPath pendiente: 'ingreso.btn_enviar'.")
        screenshot(driver, "pendiente_ingreso_btn_enviar.png")
        time.sleep(pausa_exploracion)
        return None

    logger.info("Validar Plantilla")
    click_mutante(
        driver, wait, "ingreso.btn_enviar",
        "click 'Validar Plantilla' (envía el Excel al portal)",
    )
    if dry_run():
        # Sin Excel ni validación real: verificar el botón final y terminar.
        click_mutante(
            driver, wait, "ingreso.btn_realizar_carga_masiva",
            "click 'Realizar Carga Masiva' (crea trabajadores/contratos)",
        )
        logger.warning(
            "[DRY_RUN] se omitiría: esperar fin de carga masiva. "
            "No se cargó nada al portal. excel=%s", excel,
        )
        screenshot(driver, "ingreso_dry_run_fin.png")
        return excel
    time.sleep(3)
    _aceptar_alerta_si_hay(driver)
    screenshot(driver, "ingreso_despues_enviar.png")

    if not _validacion_ok(driver):
        screenshot(driver, "ingreso_validacion_con_errores.png")
        detalle = loguear_errores_validacion(driver)
        raise RuntimeError(
            "Validación con errores (no se dispara Carga Masiva). "
            f"Detalle portal: {detalle[:500]}"
        )

    logger.info("Validación OK (0 errores). Realizar Carga Masiva…")
    btn_key = "ingreso.btn_realizar_carga_masiva"
    if xpath_pendiente(btn_key):
        logger.warning("XPath pendiente: '%s'", btn_key)
        screenshot(driver, "pendiente_ingreso_btn_carga_masiva.png")
        time.sleep(pausa_exploracion)
        return None

    WebDriverWait(driver, 60).until(
        EC.element_to_be_clickable(
            (By.XPATH, xpk(driver, btn_key, timeout=60))
        )
    )
    click_mutante(
        driver, wait, btn_key,
        "click 'Realizar Carga Masiva' (crea trabajadores/contratos)",
    )
    time.sleep(2)
    _aceptar_alerta_si_hay(driver)
    screenshot(driver, "ingreso_despues_carga_masiva.png")

    ok = esperar_carga_masiva(driver)
    if not ok:
        raise TimeoutError(
            "Carga masiva no confirmó fin a tiempo "
            "(no apareció 'Trabajadores Agregados' ni mensaje de fin)."
        )
    logger.info("Carga masiva OK. excel=%s", excel)
    return excel
