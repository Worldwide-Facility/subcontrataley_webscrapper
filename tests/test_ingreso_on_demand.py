"""Normalización de RUTs y selección on-demand del ingreso de trabajadores."""

from __future__ import annotations

import sys
import unittest
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ingreso_on_demand import (  # noqa: E402
    OMIT_INSTALACION_SIN_FAENA,
    OMIT_NO_ACTIVO,
    OMIT_NO_EN_BQ,
    OMIT_SIN_CONTRATO,
    OMIT_YA_EN_SCL,
    exigir_ruts_si_manual,
    normalizar_rut_ingreso,
    parse_ingreso_ruts,
    resolver_fecha_ingreso_faena,
    seleccionar_candidatos_on_demand,
)


@dataclass
class _Emp:
    rut_cuerpo: str
    estado: str = "Activo"
    instalacion: str = "LIDER X"


class TestNormalizarRut(unittest.TestCase):
    def test_cuerpo_solo(self):
        self.assertEqual(normalizar_rut_ingreso("12345678"), "12345678")

    def test_con_guion_dv(self):
        self.assertEqual(normalizar_rut_ingreso("12345678-9"), "12345678")

    def test_dv_pegado(self):
        self.assertEqual(normalizar_rut_ingreso("123456789"), "12345678")

    def test_con_puntos(self):
        self.assertEqual(normalizar_rut_ingreso("12.345.678-9"), "12345678")

    def test_k_mayuscula(self):
        self.assertEqual(normalizar_rut_ingreso("15666622-K"), "15666622")

    def test_vacio_e_invalido(self):
        self.assertEqual(normalizar_rut_ingreso(""), "")
        self.assertEqual(normalizar_rut_ingreso("   "), "")
        self.assertEqual(normalizar_rut_ingreso("abc"), "")

    def test_parse_csv_dedupe_orden(self):
        ruts = parse_ingreso_ruts("12345678-9, 123456789, 87654321, 12345678")
        self.assertEqual(ruts, ["12345678", "87654321"])


class TestExigirManual(unittest.TestCase):
    def test_manual_sin_ruts_falla(self):
        with patch.dict("os.environ", {"INGRESO_MODO": "manual"}, clear=False):
            with self.assertRaises(ValueError) as ctx:
                exigir_ruts_si_manual([])
            self.assertIn("INGRESO_RUTS", str(ctx.exception))

    def test_auto_sin_ruts_ok(self):
        with patch.dict("os.environ", {"INGRESO_MODO": "auto"}, clear=False):
            self.assertEqual(exigir_ruts_si_manual([]), [])


class TestSeleccionOnDemand(unittest.TestCase):
    def setUp(self):
        self.empleados = {
            "11111111": _Emp("11111111", estado="Activo", instalacion="A"),
            "22222222": _Emp("22222222", estado="Finiquitado", instalacion="A"),
            "33333333": _Emp("33333333", estado="Activo", instalacion="A"),
            "44444444": _Emp("44444444", estado="Activo", instalacion="SIN_MAPA"),
        }
        self.firmados = {"11111111", "22222222", "44444444"}
        self.scl = {"33333333"}
        self.faena = {
            "11111111": True,
            "22222222": True,
            "33333333": True,
            "44444444": False,
        }

    def test_incluido(self):
        sel = seleccionar_candidatos_on_demand(
            ["11111111-1"],
            ruts_en_scl=self.scl,
            empleados_bq=self.empleados,
            firmados=self.firmados,
            instalacion_tiene_faena=self.faena,
        )
        self.assertEqual(sel.incluidos, ["11111111"])
        self.assertEqual(sel.outcomes[0].resultado, "incluido")

    def test_ya_en_scl(self):
        sel = seleccionar_candidatos_on_demand(
            ["33333333"],
            ruts_en_scl=self.scl,
            empleados_bq=self.empleados,
            firmados=self.firmados,
            instalacion_tiene_faena=self.faena,
        )
        self.assertEqual(sel.outcomes[0].motivo, OMIT_YA_EN_SCL)

    def test_no_en_bq(self):
        sel = seleccionar_candidatos_on_demand(
            ["99999999"],
            ruts_en_scl=self.scl,
            empleados_bq=self.empleados,
            firmados=self.firmados,
            instalacion_tiene_faena=self.faena,
        )
        self.assertEqual(sel.outcomes[0].motivo, OMIT_NO_EN_BQ)

    def test_no_activo(self):
        sel = seleccionar_candidatos_on_demand(
            ["22222222"],
            ruts_en_scl=set(),
            empleados_bq=self.empleados,
            firmados=self.firmados,
            instalacion_tiene_faena=self.faena,
        )
        self.assertEqual(sel.outcomes[0].motivo, OMIT_NO_ACTIVO)

    def test_sin_contrato(self):
        emp = {"55555555": _Emp("55555555")}
        sel = seleccionar_candidatos_on_demand(
            ["55555555"],
            ruts_en_scl=set(),
            empleados_bq=emp,
            firmados=set(),
            instalacion_tiene_faena={"55555555": True},
        )
        self.assertEqual(sel.outcomes[0].motivo, OMIT_SIN_CONTRATO)

    def test_ignorar_contrato(self):
        emp = {"55555555": _Emp("55555555")}
        sel = seleccionar_candidatos_on_demand(
            ["55555555"],
            ruts_en_scl=set(),
            empleados_bq=emp,
            firmados=set(),
            ignorar_contrato_firmado=True,
            instalacion_tiene_faena={"55555555": True},
        )
        self.assertEqual(sel.incluidos, ["55555555"])

    def test_instalacion_sin_faena(self):
        sel = seleccionar_candidatos_on_demand(
            ["44444444"],
            ruts_en_scl=set(),
            empleados_bq=self.empleados,
            firmados=self.firmados,
            instalacion_tiene_faena=self.faena,
        )
        self.assertEqual(sel.outcomes[0].motivo, OMIT_INSTALACION_SIN_FAENA)

    def test_resumen_mixto(self):
        sel = seleccionar_candidatos_on_demand(
            ["11111111", "99999999", "33333333"],
            ruts_en_scl=self.scl,
            empleados_bq=self.empleados,
            firmados=self.firmados,
            instalacion_tiene_faena=self.faena,
        )
        self.assertEqual(sel.incluidos, ["11111111"])
        self.assertIn("incluidos=1", sel.resumen())
        self.assertIn("omitidos=2", sel.resumen())

    def test_no_aplica_filtros_asistencia_implicitamente(self):
        """On-demand no recibe dias/primera/corte: incluir sin esas señales."""
        sel = seleccionar_candidatos_on_demand(
            ["11111111"],
            ruts_en_scl=set(),
            empleados_bq=self.empleados,
            firmados=self.firmados,
            instalacion_tiene_faena=self.faena,
        )
        self.assertEqual(sel.incluidos, ["11111111"])


class TestFechaIngresoFaena(unittest.TestCase):
    def test_programado_usa_primera_absoluta(self):
        fecha, motivo = resolver_fecha_ingreso_faena(
            fecha_inicio_contrato=date(2026, 1, 10),
            primera_asistencia_absoluta=date(2025, 6, 1),
            primera_asistencia_desde_contrato=date(2026, 1, 15),
            on_demand=False,
        )
        self.assertEqual(fecha, "2025-06-01")
        self.assertIn("programado", motivo)

    def test_on_demand_prefer_marca_desde_contrato(self):
        fecha, motivo = resolver_fecha_ingreso_faena(
            fecha_inicio_contrato="2026-01-10",
            primera_asistencia_absoluta=date(2025, 6, 1),
            primera_asistencia_desde_contrato=date(2026, 1, 15),
            on_demand=True,
        )
        self.assertEqual(fecha, "2026-01-15")
        self.assertIn("desde_inicio_contrato", motivo)

    def test_fallback_fecha_contrato(self):
        fecha, motivo = resolver_fecha_ingreso_faena(
            fecha_inicio_contrato=date(2026, 2, 1),
            primera_asistencia_absoluta=None,
            primera_asistencia_desde_contrato=None,
            on_demand=True,
        )
        self.assertEqual(fecha, "2026-02-01")
        self.assertIn("fallback", motivo)

    def test_sin_datos(self):
        fecha, motivo = resolver_fecha_ingreso_faena(
            fecha_inicio_contrato=None,
            on_demand=True,
        )
        self.assertEqual(fecha, "")
        self.assertIn("sin_fecha", motivo)


class TestTextoValidacion(unittest.TestCase):
    def test_trunca_y_loguea(self):
        from flows import carga_ingreso_trabajadores as ingreso

        class D:
            def find_element(self, *a, **k):
                class E:
                    text = "ERR " * 1000

                return E()

        texto = ingreso._texto_validacion_portal(D(), max_chars=100)
        self.assertTrue(texto.startswith("ERR "))
        self.assertIn("truncado", texto)


if __name__ == "__main__":
    unittest.main()
