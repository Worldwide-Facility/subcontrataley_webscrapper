"""
Pipeline end-to-end: ingreso de trabajadores a Subcontrataley.

1) Descargar listado finiquitables (SCL)
2) Comparar vs ControlRoll (BQ + asistencia + contratos + faena ≤1 mes)
   — o modo on-demand con INGRESO_RUTS (sin filtros automáticos de elegibilidad)
3) Descargar plantilla vacía fresca (Crear trabajadores)
4) Rellenar Excel
5) Subir → Validar → Realizar Carga Masiva → esperar fin

Uso local:
  python run_flujo.py ingreso_trabajadores_e2e
  HEADLESS=true python ingreso_trabajadores_cloudrun.py

On-demand:
  INGRESO_RUTS=12345678-9,87654321 DRY_RUN=true python ingreso_trabajadores_cloudrun.py
"""

from __future__ import annotations

import logging
import shutil
import time
from datetime import date
from pathlib import Path

from browser import (
    click_clave_si_existe,
    click_xpath,
    click_y_esperar_descarga,
    dry_run,
    screenshot,
    xpk,
)
from comparar_trabajadores import comparar, guardar_resultado
from config import DOWNLOAD_DIR
from bq_asistencia import (
    consultar_dias_trabajados,
    consultar_primera_asistencia,
    corte_ingreso_faena,
)
from bq_empleados import consultar_empleados_activos, consultar_empleados_por_ruts
from cr_contratos import consultar_contratos_firmados
from flows import carga_ingreso_trabajadores
from flows import descargar_listado_trabajadores as dl_listado
from ingreso_on_demand import (
    OMIT_INSTALACION_SIN_FAENA,
    OutcomeRut,
    SeleccionOnDemand,
    exigir_ruts_si_manual,
    ignorar_contrato,
    parse_ingreso_ruts,
    seleccionar_candidatos_on_demand,
)
from leer_listado_trabajadores import leer_listado_trabajadores
from rellenar_plantilla_trabajadores import (
    _load_walmart_dict,
    _norm,
    construir_filas,
    escribir_plantilla,
)
from gcs_docs import rut_cuerpo

logger = logging.getLogger(__name__)

NOMBRE = "Ingreso trabajadores E2E"


def _staging_dir() -> Path:
    dest = DOWNLOAD_DIR / "staging_trabajadores" / date.today().strftime("%Y_%m_%d")
    dest.mkdir(parents=True, exist_ok=True)
    return dest


def _comparar_y_elegibles(listado: Path) -> tuple[list[str], Path]:
    """Devuelve cuerpos RUT elegibles + path elegibles_ingreso.xlsx."""
    out_dir = listado.parent
    scl = leer_listado_trabajadores(listado)
    cr = consultar_empleados_activos()
    map_cr = {e.rut_cuerpo: e for e in cr}
    map_scl = {t.rut_cuerpo: t for t in scl}
    faltan_ruts = sorted(set(map_cr) - set(map_scl))

    dias = consultar_dias_trabajados(ventana_dias=30, ruts=faltan_ruts)
    primera = consultar_primera_asistencia(ruts=faltan_ruts)
    corte = corte_ingreso_faena()
    logger.info("Corte ingreso faena: >= %s", corte.isoformat())

    contratos = consultar_contratos_firmados()
    firmados = set(contratos.keys())

    res = comparar(
        cr,
        scl,
        dias_por_rut=dias,
        firmados=firmados,
        primera_asistencia=primera,
        corte_faena=corte,
        ventana_dias=30,
        min_dias=1,
    )
    paths = guardar_resultado(res, out_dir=out_dir, listado_path=listado)
    logger.info(
        "Comparación: faltan=%s elegibles=%s faena_antigua=%s → %s",
        res.n_faltan_en_scl,
        res.n_elegibles,
        len(res.excluidos_faena_antigua),
        paths.get("elegibles"),
    )
    ruts = [e.rut_cuerpo for e in res.elegibles]
    return ruts, paths["elegibles"]


def _mapa_instalacion_tiene_faena(empleados: dict) -> dict[str, bool]:
    """RUT → True si la instalación CR tiene entrada en el diccionario Walmart."""
    walmart = _load_walmart_dict()
    out: dict[str, bool] = {}
    for cuerpo, emp in empleados.items():
        instalacion = getattr(emp, "instalacion", "") or ""
        out[cuerpo] = bool(walmart.get(_norm(instalacion)))
    return out


def _seleccionar_on_demand(
    listado: Path, ruts_solicitados: list[str]
) -> SeleccionOnDemand:
    """
    Candidatos on-demand: solo RUTs pedidos; omite ya-en-SCL / no BQ / no
    activo / sin contrato (salvo override) / instalación sin faena.
    No aplica asistencia 30d, corte faena antigua ni filtro Walmart fantasia.
    """
    scl = leer_listado_trabajadores(listado)
    ruts_scl = {t.rut_cuerpo for t in scl}
    empleados = consultar_empleados_por_ruts(ruts_solicitados)
    skip_contrato = ignorar_contrato()
    if skip_contrato:
        logger.warning(
            "INGRESO_IGNORAR_CONTRATO=true: no se exige contrato firmado"
        )
        firmados: set[str] = set(ruts_solicitados)
    else:
        firmados = set(consultar_contratos_firmados().keys())

    mapa_faena = _mapa_instalacion_tiene_faena(empleados)
    return seleccionar_candidatos_on_demand(
        ruts_solicitados,
        ruts_en_scl=ruts_scl,
        empleados_bq=empleados,
        firmados=firmados,
        ignorar_contrato_firmado=skip_contrato,
        instalacion_tiene_faena=mapa_faena,
    )


def _aplicar_exclusiones_relleno(
    sel: SeleccionOnDemand, excluidos: list[str]
) -> SeleccionOnDemand:
    """Pasa a 'omitido' los RUTs que fallaron al armar la fila de plantilla."""
    por_rut: dict[str, str] = {}
    for e in excluidos:
        if ":" not in e:
            continue
        cuerpo, resto = e.split(":", 1)
        cuerpo = rut_cuerpo(cuerpo.strip()) or cuerpo.strip()
        motivo = resto.strip()
        if motivo.startswith("instalación sin faena"):
            motivo = OMIT_INSTALACION_SIN_FAENA
        elif not motivo.startswith("dato faltante"):
            motivo = f"dato faltante {motivo}"
        por_rut[cuerpo] = motivo

    if not por_rut:
        return sel

    nuevos: list[OutcomeRut] = []
    incluidos: list[str] = []
    for o in sel.outcomes:
        if o.resultado == "incluido" and o.rut in por_rut:
            nuevos.append(
                OutcomeRut(rut=o.rut, resultado="omitido", motivo=por_rut[o.rut])
            )
        else:
            nuevos.append(o)
            if o.resultado == "incluido" and o.rut not in por_rut:
                incluidos.append(o.rut)
    return SeleccionOnDemand(incluidos=incluidos, outcomes=nuevos)


def _log_outcomes_on_demand(sel: SeleccionOnDemand) -> None:
    for o in sel.outcomes:
        logger.info("%s", o.linea_log())
    logger.info("%s", sel.resumen())


def _descargar_plantilla_vacia(driver, wait) -> Path:
    """Crear trabajadores → Descargar Nueva Plantilla → Descargar Plantilla."""
    logger.info("Descargando plantilla vacía de ingreso…")
    # Si venimos del listado ya estamos en Cargas Masivas (solo menú lateral):
    # el link superior no existe, así que es opcional.
    if click_clave_si_existe(driver, wait, "nav.paso_1", timeout=3):
        time.sleep(1)
    else:
        logger.info("nav.paso_1 no visible; ya en Cargas Masivas")
    click_xpath(driver, wait, xpk(driver, "ingreso.crear_trabajadores"))
    time.sleep(1.2)
    click_xpath(driver, wait, xpk(driver, "ingreso.descargar_plantilla"))
    time.sleep(1.2)
    screenshot(driver, "ingreso_descarga_plantilla.png")
    descargado = click_y_esperar_descarga(
        driver,
        wait,
        xpk(driver, "ingreso.btn_descargar_plantilla"),
        glob_pat="*.xlsx",
        timeout=120,
    )
    staging = _staging_dir()
    dest = staging / "plantilla_ingreso_vacia.xlsx"
    shutil.copy2(descargado, dest)
    logger.info("Plantilla vacía: %s (origen %s)", dest, descargado)
    return dest


def _rellenar(
    plantilla_vacia: Path, ruts: list[str], *, on_demand: bool = False
) -> tuple[Path | None, list[dict], list[str]]:
    staging = _staging_dir()
    out = staging / "plantilla_ingreso_trabajadores.xlsx"
    filas, excluidos = construir_filas(
        plantilla=plantilla_vacia, ruts=ruts, on_demand=on_demand
    )
    for e in excluidos:
        logger.warning("Excluido al rellenar: %s", e)
    if not filas:
        return None, [], excluidos
    path = escribir_plantilla(plantilla_vacia, filas, out)
    logger.info("Plantilla rellena: %s (%s filas)", path, len(filas))
    return path, filas, excluidos


def _log_filas_dry_run(filas: list[dict]) -> None:
    for f in filas:
        nombre = " ".join(
            p
            for p in (
                str(f.get("nombres") or "").strip(),
                str(f.get("apellido_paterno") or "").strip(),
                str(f.get("apellido_materno") or "").strip(),
            )
            if p
        )
        faena = f.get("_scl_faena") or f.get("faena_id") or ""
        logger.info(
            "[DRY_RUN] fila a cargar: RUT=%s nombre=%s faena=%s fecha_ingreso_faena=%s",
            f.get("rut"),
            nombre,
            faena,
            f.get("fecha_ingreso_faena"),
        )


def ejecutar(driver, wait) -> Path | None:
    """
    Pipeline completo con una sola sesión de navegador.

    Returns:
        Path del Excel cargado, o None si no hay elegibles / fallo.
    """
    ruts_on_demand = exigir_ruts_si_manual(parse_ingreso_ruts())
    on_demand = bool(ruts_on_demand)

    logger.info(
        "=== %s: inicio (DRY_RUN=%s on_demand=%s) ===",
        NOMBRE,
        dry_run(),
        on_demand,
    )
    if dry_run():
        logger.warning(
            "[DRY_RUN] Pipeline: lecturas (portal/BQ/CR/GCS) y escrituras LOCALES se "
            "ejecutan; la carga al portal (subir Excel / Validar / Carga Masiva) se omite. "
            "Este pipeline no escribe en GCS ni BigQuery."
        )
    if on_demand:
        logger.info(
            "Modo on-demand: %s RUT(s) solicitados (sin filtros asistencia/"
            "faena antigua/Walmart fantasia)",
            len(ruts_on_demand),
        )

    # 1) Listado SCL (también en on-demand: evitar duplicados)
    listado = dl_listado.ejecutar(driver, wait, pausa_exploracion=0)
    if listado is None:
        raise RuntimeError("No se pudo descargar listado_finiquitables")

    # 2) Comparar (offline; browser queda abierto) o selección on-demand
    sel_od: SeleccionOnDemand | None = None
    if on_demand:
        sel_od = _seleccionar_on_demand(listado, ruts_on_demand)
        ruts = list(sel_od.incluidos)
        if not ruts:
            _log_outcomes_on_demand(sel_od)
            logger.warning("Sin elegibles para ingreso; fin OK sin carga.")
            return None
    else:
        ruts, _elig_path = _comparar_y_elegibles(listado)
        if not ruts:
            logger.warning("Sin elegibles para ingreso; fin OK sin carga.")
            return None

    # 3) Plantilla vacía fresca del portal
    vacia = _descargar_plantilla_vacia(driver, wait)

    # 4) Rellenar
    plantilla, filas, excluidos = _rellenar(vacia, ruts, on_demand=on_demand)
    if on_demand and sel_od is not None:
        sel_od = _aplicar_exclusiones_relleno(sel_od, excluidos)
        _log_outcomes_on_demand(sel_od)
    if not filas or plantilla is None:
        if on_demand:
            logger.warning("Sin filas tras rellenar on-demand; fin OK sin carga.")
            return None
        raise RuntimeError("Sin filas para escribir en la plantilla de ingreso")
    if dry_run():
        _log_filas_dry_run(filas)

    # 5) Subir + validar + carga masiva
    cargado = carga_ingreso_trabajadores.ejecutar(
        driver,
        wait,
        plantilla=plantilla,
        pausa_exploracion=0,
        ya_logueado=True,
    )
    if cargado is None:
        raise RuntimeError("Fallo en validación/carga masiva de ingreso")
    logger.info(
        "=== %s: %s excel=%s ===", NOMBRE,
        "DRY_RUN (nada cargado)" if dry_run() else "OK", cargado,
    )
    return cargado
