"""Proveedor de archivos para documentos vigentes del trabajador.

Esta capa desacopla el flujo de carga masiva de cualquier ruta concreta.

Selección por env:
  DOCUMENTOS_TRABAJADOR_FUENTE=local|gcs   (default: local)
  DOCUMENTOS_TRABAJADOR_LOCAL_ROOT=...    (obligatorio si fuente=local)

Layouts:
  - local (mayoría): {LOCAL_ROOT}/{tipo_clave}/*.pdf  con RUT al inicio del nombre
  - local CertificadoOS10: {LOCAL_ROOT}/Certificado/{SPD|OS10}/*.pdf
    (misma preferencia SPD → OS10 que GCS)
  - gcs (mayoría): layout vigente Trabajadores/{rut}/{tipo}/*.pdf
  - gcs CertificadoOS10: Trabajadores/{rut}/Certificado/{SPD|OS10}/*.pdf
    (preferencia SPD; fallback OS10; sin archivo → RUT faltante)
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from gcs_docs import (
    CERTIFICADO_OS10_CARPETA,
    CERTIFICADO_OS10_PREFERENCIA,
    DocGCS,
    TIPO_CERTIFICADO_OS10,
    buscar_docs_tipo,
    descargar_docs,
    rut_cuerpo,
    seleccionar_certificado_os10_por_rut,
)

logger = logging.getLogger(__name__)

_RUT_EN_NOMBRE = re.compile(r"^(\d{7,8})")


@dataclass(frozen=True)
class ArchivoDocumento:
    """Referencia opaca a un PDF listo para rellenar plantilla + materializar."""

    rut_cuerpo: str
    nombre: str  # nombre_de_archivo en la plantilla del portal
    ref: str  # path local o ruta GCS (según proveedor)
    tipo: str


class ProveedorArchivosTrabajador(Protocol):
    """Contrato mínimo: índice por RUT + materializar a disco local."""

    nombre: str

    def indice_por_rut(self, tipo_clave: str) -> dict[str, ArchivoDocumento]:
        ...

    def materializar(
        self, archivos: list[ArchivoDocumento], staging: Path
    ) -> list[Path]:
        ...


def fuente_desde_env(
    env_fuente: str = "DOCUMENTOS_TRABAJADOR_FUENTE",
    env_local_root: str = "DOCUMENTOS_TRABAJADOR_LOCAL_ROOT",
) -> str:
    return (os.environ.get(env_fuente) or "local").strip().lower()


def proveedor_desde_env(
    env_fuente: str = "DOCUMENTOS_TRABAJADOR_FUENTE",
    env_local_root: str = "DOCUMENTOS_TRABAJADOR_LOCAL_ROOT",
) -> ProveedorArchivosTrabajador:
    """Factory configurable (local|gcs)."""
    fuente = fuente_desde_env(env_fuente)
    if fuente == "local":
        root = (os.environ.get(env_local_root) or "").strip()
        if not root:
            raise ValueError(
                f"DOCUMENTOS_TRABAJADOR_FUENTE=local requiere {env_local_root}."
            )
        return ProveedorLocal(Path(root))
    if fuente == "gcs":
        return ProveedorGcs()
    raise ValueError(
        f"DOCUMENTOS_TRABAJADOR_FUENTE inválida: {fuente!r} (use local|gcs)"
    )


class ProveedorLocal:
    """Carpeta local: {root}/{tipo_clave}/*.pdf (OS10: Certificado/SPD|OS10)."""

    nombre = "local"

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()

    def _indice_carpeta(
        self, carpeta: Path, tipo_clave: str
    ) -> dict[str, ArchivoDocumento]:
        if not carpeta.is_dir():
            return {}
        out: dict[str, ArchivoDocumento] = {}
        for pdf in sorted(carpeta.glob("*.pdf")):
            m = _RUT_EN_NOMBRE.match(pdf.name)
            if not m:
                logger.warning(
                    "[proveedor-local] Sin RUT al inicio del nombre, se omite: %s",
                    pdf.name,
                )
                continue
            cuerpo = rut_cuerpo(m.group(1))
            arch = ArchivoDocumento(
                rut_cuerpo=cuerpo,
                nombre=pdf.name,
                ref=str(pdf),
                tipo=tipo_clave,
            )
            out.setdefault(cuerpo, arch)
        return out

    def _indice_certificado_os10(self) -> dict[str, ArchivoDocumento]:
        base = self.root / CERTIFICADO_OS10_CARPETA
        por_variante = {
            v: self._indice_carpeta(base / v, TIPO_CERTIFICADO_OS10)
            for v in CERTIFICADO_OS10_PREFERENCIA
        }
        out = seleccionar_certificado_os10_por_rut(
            por_variante["SPD"], por_variante["OS10"]
        )
        logger.info(
            "[proveedor-local] tipo=%s | root=%s | spd=%s os10=%s seleccionados=%s",
            TIPO_CERTIFICADO_OS10,
            base,
            len(por_variante["SPD"]),
            len(por_variante["OS10"]),
            len(out),
        )
        return out

    def indice_por_rut(self, tipo_clave: str) -> dict[str, ArchivoDocumento]:
        if tipo_clave == TIPO_CERTIFICADO_OS10:
            return self._indice_certificado_os10()
        carpeta = self.root / tipo_clave
        if not carpeta.is_dir():
            logger.warning(
                "[proveedor-local] No existe carpeta %s",
                carpeta,
            )
            return {}
        out = self._indice_carpeta(carpeta, tipo_clave)
        logger.info(
            "[proveedor-local] tipo=%s | root=%s | ruts=%s",
            tipo_clave,
            carpeta,
            len(out),
        )
        return out

    def materializar(
        self, archivos: list[ArchivoDocumento], staging: Path
    ) -> list[Path]:
        staging = Path(staging)
        staging.mkdir(parents=True, exist_ok=True)
        paths: list[Path] = []
        vistos: set[str] = set()
        for a in archivos:
            if a.nombre in vistos:
                continue
            vistos.add(a.nombre)
            src = Path(a.ref)
            dest = staging / a.nombre
            if src.resolve() != dest.resolve():
                shutil.copy2(src, dest)
            paths.append(dest)
        return paths


class ProveedorGcs:
    """GCS: layout vigente; CertificadoOS10 usa Certificado/SPD|OS10."""

    nombre = "gcs"

    def indice_por_rut(self, tipo_clave: str) -> dict[str, ArchivoDocumento]:
        docs_idx, _periodo = buscar_docs_tipo(tipo_clave, layout="vigente")
        out = {
            rut: ArchivoDocumento(
                rut_cuerpo=doc.rut_cuerpo,
                nombre=doc.nombre,
                ref=doc.ruta_gcs,
                tipo=doc.tipo,
            )
            for rut, doc in docs_idx.items()
        }
        logger.info(
            "[proveedor-gcs] tipo=%s | ruts=%s",
            tipo_clave,
            len(out),
        )
        return out

    def materializar(
        self, archivos: list[ArchivoDocumento], staging: Path
    ) -> list[Path]:
        docs = [
            DocGCS(
                nombre=a.nombre,
                ruta_gcs=a.ref,
                rut_cuerpo=a.rut_cuerpo,
                tipo=a.tipo,
            )
            for a in archivos
        ]
        return descargar_docs(docs, staging)


# Alias retrocompatible (imports/tests antiguos)
ProveedorGcsProvisional = ProveedorGcs
