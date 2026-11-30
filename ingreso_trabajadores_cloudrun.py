#!/usr/bin/env python3
"""
Entry point Cloud Run Job: ingreso de trabajadores en Subcontrataley.

Pipeline: listado SCL → comparar CR/BQ → plantilla fresca → rellenar →
validar → realizar carga masiva (espera fin).

Variables de entorno requeridas:
  SUBCONTRATALEY_USERNAME
  SUBCONTRATALEY_PASSWORD

Opcionales:
  TOKEN_CR_CONTRATOS / TOKEN_DOCUMENTOS_CONTRATOS
  GCS_CREDENTIALS_PATH (local); en Cloud Run usa ADC de la SA del Job
  HEADLESS=true (default en Cloud Run)
  INGRESO_CARGA_TIMEOUT=600
  DOWNLOAD_DIR / DEBUG_DIR
  CHROME_BIN / CHROMEDRIVER_PATH (Dockerfile)
  INGRESO_RUTS=12345678-9,87654321   # modo on-demand (solo esos RUTs)
  INGRESO_IGNORAR_CONTRATO=true      # on-demand: no exigir contrato firmado
  INGRESO_MODO=manual                # job manual: exige INGRESO_RUTS
  DRY_RUN=true                       # rellena local; no sube/valida/confirma

Jobs:
  subcontrataley-ingreso-trabajadores        → programado (sin INGRESO_RUTS)
  subcontrataley-ingreso-trabajadores-manual → on-demand (INGRESO_MODO=manual)

Local headless:
  HEADLESS=true python ingreso_trabajadores_cloudrun.py
  INGRESO_RUTS=12345678-9 DRY_RUN=true HEADLESS=true python ingreso_trabajadores_cloudrun.py
"""

from __future__ import annotations

import logging
import sys
import time

from browser import iniciar_navegador, screenshot
from config import DRY_RUN, DOWNLOAD_DIR, HEADLESS, IS_CLOUD_RUN, mascarar, require_credentials
from errores_operativos import registrar_fallo
from flows.pipeline_ingreso_trabajadores import ejecutar
from ingreso_on_demand import es_modo_manual, exigir_ruts_si_manual, parse_ingreso_ruts

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger(__name__)


def main() -> int:
    logger.info(
        "=== Ingreso trabajadores Cloud Run | headless=%s cloud=%s downloads=%s "
        "modo=%s ===",
        HEADLESS,
        IS_CLOUD_RUN,
        DOWNLOAD_DIR,
        "manual" if es_modo_manual() else "auto",
    )
    try:
        ruts = exigir_ruts_si_manual(parse_ingreso_ruts())
    except ValueError as exc:
        logger.error("%s", exc)
        return 2
    if ruts:
        logger.info("INGRESO_RUTS on-demand: %s RUT(s)", len(ruts))

    user, _ = require_credentials()
    logger.info("DRY_RUN=%s (true = no sube archivos ni confirma cargas)", DRY_RUN)
    logger.info("Usuario portal: %s", mascarar(user))

    driver = None
    try:
        driver, wait = iniciar_navegador(headless=True if IS_CLOUD_RUN else None)
        plantilla = ejecutar(driver, wait)
        logger.info("OK fin de pipeline. excel=%s", plantilla)
        if not IS_CLOUD_RUN:
            time.sleep(15)
        return 0
    except Exception as exc:
        if driver is not None:
            try:
                screenshot(driver, "error_ingreso_trabajadores_cloudrun.png")
            except Exception:
                pass
        return registrar_fallo(logger, "ingreso trabajadores", exc)
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass
            logger.info("Navegador cerrado")


if __name__ == "__main__":
    sys.exit(main())
