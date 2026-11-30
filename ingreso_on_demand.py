"""
Modo on-demand del ingreso de trabajadores (INGRESO_RUTS).

Cuando ``INGRESO_RUTS`` está definido, el pipeline arma la lista de candidatos
SOLO desde esos RUTs (sin filtros automáticos de elegibilidad del job
programado). El operador decide quién entra; el flujo aún:

  - omite RUTs ya presentes en el listado SCL (finiquitables) — no duplicar
  - exige estado Activo en BQ
  - exige contrato firmado (salvo ``INGRESO_IGNORAR_CONTRATO=true``)
  - omite si faltan datos para armar la fila o la instalación no tiene faena

Fecha ingreso a faena (on-demand, o sin marcas de asistencia):
  1. primera marca de asistencia en/después de la fecha de ingreso al contrato
     (fecha_de_ingreso en BQ / ControlRoll)
  2. si no hay marcas desde esa fecha → fecha de ingreso BQ/CR

Documentado también en README.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Iterable

from gcs_docs import rut_cuerpo

logger = logging.getLogger(__name__)

# Motivos de omisión (texto estable para logs / tests).
OMIT_YA_EN_SCL = "ya en SCL"
OMIT_NO_EN_BQ = "no encontrado en BQ"
OMIT_NO_ACTIVO = "no activo"
OMIT_SIN_CONTRATO = "sin contrato firmado"
OMIT_INSTALACION_SIN_FAENA = "instalación sin faena mapeada"


def ingreso_modo() -> str:
    """``manual`` | ``auto`` (default). El job manual fija INGRESO_MODO=manual."""
    return (os.getenv("INGRESO_MODO") or "auto").strip().lower()


def es_modo_manual() -> bool:
    return ingreso_modo() == "manual"


def ignorar_contrato() -> bool:
    return os.getenv("INGRESO_IGNORAR_CONTRATO", "false").lower() in (
        "1",
        "true",
        "yes",
    )


def normalizar_rut_ingreso(raw: str) -> str:
    """
    Normaliza un RUT de operador a cuerpo numérico (sin DV).

    Acepta: ``12345678``, ``12345678-9``, ``123456789`` (DV pegado),
    y variantes con puntos. Vacío / inválido → ``""``.
    """
    if raw is None:
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    cuerpo = rut_cuerpo(s)
    if not cuerpo:
        return ""
    # Cuerpo chileno típico: 7–8 dígitos
    if not re.fullmatch(r"\d{7,8}", cuerpo):
        return ""
    return cuerpo


def parse_ingreso_ruts(raw: str | None = None) -> list[str]:
    """
    Parsea ``INGRESO_RUTS`` (CSV) → lista de cuerpos RUT únicos, orden de aparición.

    Si ``raw`` es None, lee la env var.
    """
    texto = raw if raw is not None else os.getenv("INGRESO_RUTS", "")
    out: list[str] = []
    vistos: set[str] = set()
    for part in str(texto or "").split(","):
        cuerpo = normalizar_rut_ingreso(part)
        if not cuerpo:
            token = part.strip()
            if token:
                logger.warning("INGRESO_RUTS: token inválido omitido: %r", token)
            continue
        if cuerpo in vistos:
            continue
        vistos.add(cuerpo)
        out.append(cuerpo)
    return out


def exigir_ruts_si_manual(ruts: list[str] | None = None) -> list[str]:
    """
    En job manual (INGRESO_MODO=manual) exige INGRESO_RUTS no vacío.

    Returns:
        Lista de RUTs (posiblemente vacía en modo auto sin env).
    Raises:
        SystemExit-compatible ValueError si manual sin RUTs.
    """
    lista = list(ruts) if ruts is not None else parse_ingreso_ruts()
    if es_modo_manual() and not lista:
        raise ValueError(
            "INGRESO_MODO=manual requiere INGRESO_RUTS con al menos un RUT. "
            "Ejemplo: gcloud run jobs execute "
            "subcontrataley-ingreso-trabajadores-manual "
            "--region=us-east1 "
            "--update-env-vars=INGRESO_RUTS=12345678-9,87654321,DRY_RUN=true"
        )
    return lista


@dataclass
class OutcomeRut:
    rut: str
    resultado: str  # "incluido" | "omitido"
    motivo: str = ""  # vacío si incluido; si omitido, uno de OMIT_* o "dato faltante X"

    def linea_log(self) -> str:
        if self.resultado == "incluido":
            return f"RUT {self.rut}: incluido"
        return f"RUT {self.rut}: omitido ({self.motivo})"


@dataclass
class SeleccionOnDemand:
    incluidos: list[str] = field(default_factory=list)
    outcomes: list[OutcomeRut] = field(default_factory=list)

    def resumen(self) -> str:
        n_inc = sum(1 for o in self.outcomes if o.resultado == "incluido")
        n_omit = sum(1 for o in self.outcomes if o.resultado == "omitido")
        por_motivo: dict[str, int] = {}
        for o in self.outcomes:
            if o.resultado != "omitido":
                continue
            por_motivo[o.motivo] = por_motivo.get(o.motivo, 0) + 1
        detalle = ", ".join(f"{k}={v}" for k, v in sorted(por_motivo.items()))
        base = f"Resumen on-demand: solicitados={len(self.outcomes)} incluidos={n_inc} omitidos={n_omit}"
        return f"{base}" + (f" ({detalle})" if detalle else "")


def seleccionar_candidatos_on_demand(
    ruts_solicitados: Iterable[str],
    *,
    ruts_en_scl: set[str],
    empleados_bq: dict[str, Any],
    firmados: set[str],
    ignorar_contrato_firmado: bool = False,
    instalacion_tiene_faena: dict[str, bool] | None = None,
) -> SeleccionOnDemand:
    """
    Decide incluido/omitido por cada RUT solicitado (sin filtros de asistencia /
    faena antigua / Walmart). ``empleados_bq`` debe indexar por rut_cuerpo y
    exponer ``.estado`` (y opcionalmente ``.instalacion``).

    ``instalacion_tiene_faena``: rut → bool; si se pasa, omite con
    ``instalación sin faena mapeada`` cuando False. Si es None, no se evalúa
    aquí (queda para el relleno de plantilla).
    """
    sel = SeleccionOnDemand()
    for raw in ruts_solicitados:
        cuerpo = normalizar_rut_ingreso(raw) or rut_cuerpo(raw)
        if not cuerpo:
            sel.outcomes.append(
                OutcomeRut(rut=str(raw).strip(), resultado="omitido", motivo="dato faltante RUT inválido")
            )
            continue
        if cuerpo in ruts_en_scl:
            sel.outcomes.append(
                OutcomeRut(rut=cuerpo, resultado="omitido", motivo=OMIT_YA_EN_SCL)
            )
            continue
        emp = empleados_bq.get(cuerpo)
        if emp is None:
            sel.outcomes.append(
                OutcomeRut(rut=cuerpo, resultado="omitido", motivo=OMIT_NO_EN_BQ)
            )
            continue
        estado = str(getattr(emp, "estado", "") or "").strip()
        if estado.lower() != "activo":
            sel.outcomes.append(
                OutcomeRut(rut=cuerpo, resultado="omitido", motivo=OMIT_NO_ACTIVO)
            )
            continue
        if not ignorar_contrato_firmado and cuerpo not in firmados:
            sel.outcomes.append(
                OutcomeRut(rut=cuerpo, resultado="omitido", motivo=OMIT_SIN_CONTRATO)
            )
            continue
        if instalacion_tiene_faena is not None and not instalacion_tiene_faena.get(
            cuerpo, False
        ):
            sel.outcomes.append(
                OutcomeRut(
                    rut=cuerpo, resultado="omitido", motivo=OMIT_INSTALACION_SIN_FAENA
                )
            )
            continue
        sel.incluidos.append(cuerpo)
        sel.outcomes.append(OutcomeRut(rut=cuerpo, resultado="incluido"))
    return sel


def _a_date(v: Any) -> date | None:
    if v is None or str(v).strip() == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    t = str(v).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(t[:10], fmt).date()
        except ValueError:
            continue
    try:
        return date.fromisoformat(t[:10])
    except ValueError:
        return None


def resolver_fecha_ingreso_faena(
    *,
    fecha_inicio_contrato: Any,
    primera_asistencia_absoluta: date | None = None,
    primera_asistencia_desde_contrato: date | None = None,
    on_demand: bool = False,
) -> tuple[str, str]:
    """
    Elige fecha_ingreso_faena y documenta el criterio.

    Returns:
        (fecha_iso, motivo) donde motivo explica la fuente elegida.

    Reglas:
      - Modo normal con marcas y no on_demand: usa primera asistencia absoluta
        (comportamiento histórico del job programado).
      - On-demand, o sin marcas: preferir primera marca ≥ fecha inicio contrato;
        si no hay, usar fecha inicio contrato (BQ/CR).
    """
    inicio = _a_date(fecha_inicio_contrato)
    if not on_demand and primera_asistencia_absoluta is not None:
        return (
            primera_asistencia_absoluta.isoformat(),
            "primera_asistencia_absoluta (modo programado)",
        )

    # On-demand o sin marcas en programado (fallback defensivo al rellenar)
    if primera_asistencia_desde_contrato is not None:
        return (
            primera_asistencia_desde_contrato.isoformat(),
            "primera_asistencia_desde_inicio_contrato",
        )
    # Si nos pasaron la absoluta y es ≥ inicio, también sirve
    if (
        primera_asistencia_absoluta is not None
        and inicio is not None
        and primera_asistencia_absoluta >= inicio
    ):
        return (
            primera_asistencia_absoluta.isoformat(),
            "primera_asistencia_absoluta (>= inicio contrato)",
        )
    if (
        primera_asistencia_absoluta is not None
        and inicio is None
        and on_demand
    ):
        # Sin fecha contrato: mejor marca conocida que nada
        return (
            primera_asistencia_absoluta.isoformat(),
            "primera_asistencia_absoluta (sin fecha contrato)",
        )
    if inicio is not None:
        return (
            inicio.isoformat(),
            "fallback_fecha_ingreso_contrato_bq_cr",
        )
    return ("", "sin_fecha_disponible")
