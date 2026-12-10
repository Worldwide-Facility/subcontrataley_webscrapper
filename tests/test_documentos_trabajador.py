"""Catálogo, select de tipo, proveedor y mismo flujo plantillas que pagos."""

from __future__ import annotations

import inspect
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flows import FLUJOS_CARGA  # noqa: E402
from flows.carga_documento_unico import ejecutar_carga_un_documento  # noqa: E402
from flows.documentos_trabajador import (  # noqa: E402
    DOCUMENTOS_TRABAJADOR,
    documentos_desde_env,
    ejecutar_carga_documento_trabajador,
    seleccionar_documentos,
    usa_mismo_flujo_plantillas,
)
from flows.nivel_carga import NivelCarga  # noqa: E402
from flows.pagos_config import TODOS_PAGOS  # noqa: E402
from flows.proveedor_documentos_trabajador import (  # noqa: E402
    ProveedorLocal,
    fuente_desde_env,
    proveedor_desde_env,
)
from gcs_docs import (  # noqa: E402
    CERTIFICADO_OS10_PREFERENCIA,
    DocGCS,
    TIPOS_PERSONALES_SCL,
    TIPO_CERTIFICADO_OS10,
    es_pdf_certificado_os10,
    seleccionar_certificado_os10_por_rut,
)
from xpaths import XPATHS  # noqa: E402

NOMBRES_UI = (
    "Capacitación para Pers. Trab. en Prevención de Riesgos Laborales",
    "Capacitación Uso y Mantención de EPP",
    "Certificado Curso de Guardia de Seguridad (OS10 o SPD)",
    "Certificado de Antecedentes",
    "Contratos de Trabajo",
    "Cédulas de Identidad",
    "Entrega EPP",
    "Guía Práctica de Seguridad",
    "Recepción Reglamento Especial de Empresas Contratistas (Trabajador)",
    "Registro Difusión Trabajador Reglamento Interno",
    "Seguro de Vida Individual Trabajador",
    "Toma Conoc. Trab. Matriz IPER del Contratista",
    "Toma Conoc. Trab. Procedimiento de Trabajo Seguro",
    "Toma Conoc. Trab. Programa de Trabajo Preventivo",
    "Toma de Conoc. de Trab. Información de Riesgos Laborales",
)


def test_quince_claves_y_nombres_literales():
    claves = [d.clave for d in DOCUMENTOS_TRABAJADOR]
    assert len(claves) == 15
    assert len(set(claves)) == 15
    assert tuple(d.nombre_ui for d in DOCUMENTOS_TRABAJADOR) == NOMBRES_UI
    assert len({d.tipo_gcs for d in DOCUMENTOS_TRABAJADOR}) == 15


def test_nivel_persona_metadato_misma_nav():
    for doc in DOCUMENTOS_TRABAJADOR:
        assert doc.nivel == NivelCarga.PERSONA
        assert usa_mismo_flujo_plantillas(doc)


def test_pagos_nivel_faena():
    for cfg in TODOS_PAGOS:
        assert cfg.nivel == NivelCarga.FAENA


def test_sin_xpaths_persona_inventados():
    assert not any(k.startswith("persona.") for k in XPATHS)


def test_contratos_usa_clave_contrato():
    doc = next(d for d in DOCUMENTOS_TRABAJADOR if d.clave == "contratos_trabajo")
    assert doc.tipo_gcs == "Contrato"
    assert doc.nombre_ui == "Contratos de Trabajo"


def test_certificado_os10_mapea_portal_y_tipo_gcs():
    doc = next(d for d in DOCUMENTOS_TRABAJADOR if d.clave == "certificado_os10")
    assert doc.nombre_ui == "Certificado Curso de Guardia de Seguridad (OS10 o SPD)"
    assert doc.tipo_gcs == TIPO_CERTIFICADO_OS10 == "CertificadoOS10"
    assert CERTIFICADO_OS10_PREFERENCIA == ("SPD", "OS10")


def test_tipos_catalogo_en_scl():
    for doc in DOCUMENTOS_TRABAJADOR:
        assert doc.tipo_gcs in TIPOS_PERSONALES_SCL


def test_flujos_registrados():
    for doc in DOCUMENTOS_TRABAJADOR:
        nombre, ejecutar = FLUJOS_CARGA[doc.clave]
        assert nombre == doc.nombre_ui
        assert callable(ejecutar)


def test_seleccionar_y_env(monkeypatch):
    assert [d.clave for d in seleccionar_documentos(["cedulas_identidad"])] == [
        "cedulas_identidad"
    ]
    with pytest.raises(ValueError, match="desconocidas"):
        seleccionar_documentos(["x"])
    monkeypatch.delenv("DOCUMENTOS_TRABAJADOR_CLAVES", raising=False)
    assert len(documentos_desde_env()) == 15
    monkeypatch.setenv("DOCUMENTOS_TRABAJADOR_CLAVES", "seguro_vida")
    assert [d.clave for d in documentos_desde_env()] == ["seguro_vida"]


def test_proveedor_local(monkeypatch, tmp_path):
    monkeypatch.setenv("DOCUMENTOS_TRABAJADOR_FUENTE", "local")
    monkeypatch.delenv("DOCUMENTOS_TRABAJADOR_LOCAL_ROOT", raising=False)
    with pytest.raises(ValueError, match="LOCAL_ROOT"):
        proveedor_desde_env()
    monkeypatch.setenv("DOCUMENTOS_TRABAJADOR_LOCAL_ROOT", str(tmp_path))
    assert isinstance(proveedor_desde_env(), ProveedorLocal)
    assert fuente_desde_env() == "local"

    tipo = "CedulaIdentidad"
    (tmp_path / tipo).mkdir()
    (tmp_path / tipo / "12345678_ci.pdf").write_bytes(b"%PDF")
    idx = ProveedorLocal(tmp_path).indice_por_rut(tipo)
    assert "12345678" in idx


def test_flujo_usa_plantillas_existentes_y_select_nombre_ui(monkeypatch, tmp_path):
    """Misma nav que pagos (llegar_a_cargar_plantillas); select = nombre_ui."""
    llamado = {}

    def fake_llegar(driver, wait):
        llamado["nav"] = "plantillas"

    def fake_elegir(driver, wait, clave, tipo_ui):
        llamado["tipo_ui"] = tipo_ui
        return "octubre 2026"

    def fake_descarga(*_a, **_k):
        return tmp_path / "plantilla.xlsx"

    def fake_rellenar(plantilla, **kwargs):
        class R:
            plantilla = tmp_path / "rellena.xlsx"
            filas = 1
            eliminadas = 0
            archivos = []

        (tmp_path / "rellena.xlsx").write_bytes(b"x")
        return R()

    def fake_materializar(self, archivos, staging):
        return [tmp_path / "a.pdf"]

    def fake_carga(driver, wait, **kwargs):
        llamado["carga"] = kwargs["etiqueta"]
        llamado["nivel"] = kwargs["nivel"]
        return kwargs["plantilla"]

    monkeypatch.setattr(
        "flows.documentos_trabajador.llegar_a_cargar_plantillas", fake_llegar
    )
    monkeypatch.setattr(
        "flows.documentos_trabajador._elegir_tipo_y_periodo", fake_elegir
    )
    monkeypatch.setattr(
        "flows.documentos_trabajador.screenshot", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "flows.documentos_trabajador.xpk", lambda *_a, **_k: "//fake"
    )
    monkeypatch.setattr(
        "flows.documentos_trabajador.click_y_esperar_descarga", fake_descarga
    )
    monkeypatch.setattr(
        "flows.documentos_trabajador.rellenar_plantilla_desde_archivos", fake_rellenar
    )
    monkeypatch.setattr(
        "flows.documentos_trabajador.ejecutar_carga_masiva_excel_y_pdfs", fake_carga
    )
    monkeypatch.setattr(ProveedorLocal, "materializar", fake_materializar)
    monkeypatch.setattr(
        ProveedorLocal,
        "indice_por_rut",
        lambda self, t: {"1": type("A", (), {"nombre": "a.pdf", "rut_cuerpo": "1"})()},
    )

    cfg = next(d for d in DOCUMENTOS_TRABAJADOR if d.clave == "cedulas_identidad")
    out = ejecutar_carga_documento_trabajador(
        None, None, cfg, proveedor=ProveedorLocal(tmp_path)
    )
    assert llamado["nav"] == "plantillas"
    assert llamado["tipo_ui"] == cfg.nombre_ui == "Cédulas de Identidad"
    assert llamado["nivel"] == NivelCarga.PERSONA
    assert out == tmp_path / "rellena.xlsx"


def test_pagos_intactos_sin_carga_masiva_compartida():
    src = inspect.getsource(ejecutar_carga_un_documento)
    assert "carga_masiva_compartida" not in src
    assert "asegurar_resultado_post_carga" not in src


def test_asegurar_post_carga():
    from browser import asegurar_resultado_post_carga

    with pytest.raises(RuntimeError, match="Post-carga falló"):
        asegurar_resultado_post_carga({"ok": False}, etiqueta="t")
    with pytest.raises(RuntimeError, match="subidos=0"):
        asegurar_resultado_post_carga(
            {"ok": True, "subidos": 0, "errores": 2}, etiqueta="t"
        )


def _doc(rut: str, variante: str, nombre: str | None = None) -> DocGCS:
    nombre = nombre or f"{rut}_{variante}.pdf"
    return DocGCS(
        nombre=nombre,
        ruta_gcs=f"Trabajadores/{rut}/Certificado/{variante}/{nombre}",
        rut_cuerpo=rut,
        tipo=TIPO_CERTIFICADO_OS10,
    )


def test_es_pdf_certificado_os10_ruta_canonica():
    assert es_pdf_certificado_os10(
        "Trabajadores/12345678/Certificado/SPD/12345678_spd.pdf", "SPD"
    )
    assert es_pdf_certificado_os10(
        "Trabajadores/12345678-9/Certificado/OS10/x.pdf", "OS10"
    )
    # vigente plano u otra variante → no
    assert not es_pdf_certificado_os10(
        "Trabajadores/12345678/CertificadoOS10/x.pdf", "SPD"
    )
    assert not es_pdf_certificado_os10(
        "Trabajadores/12345678/Certificado/SPD/x.pdf", "OS10"
    )
    assert not es_pdf_certificado_os10(
        "Trabajadores/12345678/Certificado/SPD/sub/x.pdf", "SPD"
    )


def test_seleccion_spd_primero_os10_fallback():
    spd = {
        "11111111": _doc("11111111", "SPD", "solo_spd.pdf"),
        "22222222": _doc("22222222", "SPD", "ambos_spd.pdf"),
    }
    os10 = {
        "22222222": _doc("22222222", "OS10", "ambos_os10.pdf"),
        "33333333": _doc("33333333", "OS10", "solo_os10.pdf"),
    }
    idx = seleccionar_certificado_os10_por_rut(spd, os10)
    assert set(idx) == {"11111111", "22222222", "33333333"}
    assert idx["11111111"].nombre == "solo_spd.pdf"
    assert idx["22222222"].nombre == "ambos_spd.pdf"  # SPD gana
    assert idx["33333333"].nombre == "solo_os10.pdf"
    # Sin SPD ni OS10 → ausente (no falla)
    assert "99999999" not in idx


def test_seleccion_solo_os10_si_no_hay_spd():
    idx = seleccionar_certificado_os10_por_rut(
        {},
        {"15666622": _doc("15666622", "OS10")},
    )
    assert list(idx) == ["15666622"]
    assert "OS10" in idx["15666622"].ruta_gcs


def test_seleccion_vacia_si_ninguno():
    assert seleccionar_certificado_os10_por_rut({}, {}) == {}


def test_proveedor_local_certificado_os10_spd_preferido(tmp_path):
    base = tmp_path / "Certificado"
    (base / "SPD").mkdir(parents=True)
    (base / "OS10").mkdir(parents=True)
    (base / "SPD" / "11111111_spd.pdf").write_bytes(b"%PDF-spd")
    (base / "OS10" / "11111111_os10.pdf").write_bytes(b"%PDF-os10")
    (base / "OS10" / "22222222_os10.pdf").write_bytes(b"%PDF-os10-only")
    # RUT sin certificado: no se crea archivo → ausente del índice
    idx = ProveedorLocal(tmp_path).indice_por_rut(TIPO_CERTIFICADO_OS10)
    assert set(idx) == {"11111111", "22222222"}
    assert idx["11111111"].nombre == "11111111_spd.pdf"
    assert idx["22222222"].nombre == "22222222_os10.pdf"
    assert "33333333" not in idx


def test_otros_tipos_local_siguen_carpeta_plana(tmp_path):
    tipo = "CedulaIdentidad"
    (tmp_path / tipo).mkdir()
    (tmp_path / tipo / "12345678_ci.pdf").write_bytes(b"%PDF")
    idx = ProveedorLocal(tmp_path).indice_por_rut(tipo)
    assert set(idx) == {"12345678"}
    assert idx["12345678"].nombre == "12345678_ci.pdf"


def test_buscar_docs_tipo_certificado_os10_usa_preferencia(monkeypatch):
    from gcs_docs import buscar_docs_tipo

    llamado = {}

    def fake_buscar():
        llamado["ok"] = True
        return {"11111111": _doc("11111111", "SPD")}

    monkeypatch.setattr("gcs_docs.buscar_certificados_os10", fake_buscar)
    idx, periodo = buscar_docs_tipo(TIPO_CERTIFICADO_OS10, layout="vigente")
    assert llamado["ok"] is True
    assert periodo == "vigente"
    assert idx["11111111"].nombre.endswith("_SPD.pdf") or "SPD" in idx[
        "11111111"
    ].ruta_gcs

    # Otros tipos vigentes no pasan por buscar_certificados_os10
    llamado.clear()

    def fake_listar(tipo, periodo, **kwargs):
        assert tipo == "CedulaIdentidad"
        return []

    monkeypatch.setattr("gcs_docs.listar_docs_periodo", fake_listar)
    idx2, _ = buscar_docs_tipo("CedulaIdentidad", layout="vigente")
    assert llamado == {}
    assert idx2 == {}
