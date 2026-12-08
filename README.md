# Subcontrataley webscraper

Scraper Selenium del portal [Subcontrataley](https://www5.subcontrataley.cl/login.php).

## Estructura

```
flows/                         # lógica de cada rama
auditor/                       # auditor Subcontrataley (cruce GCS/BQ + workflows F1)
*_cloudrun.py                  # entry points Cloud Run Job (igual que documentos-instalaciones)
cloudbuild.yaml                # 1 imagen → N jobs
deploy_jobs.sh                 # deploy manual de todos los jobs
deploy_auditor.sh              # deploy SOLO del job auditor (SIN scheduler)
run_flujo.py                   # CLI local por rama
```

## Setup

```bash
cd subcontrataley_webscrapper
pip install -r requirements.txt
cp env.example .env   # completar password (comillas si tiene #)
```

## Cloud Run Jobs

Misma forma que `cargas_documentos_instalaciones_webscrapper`:

- **1 imagen** `gcr.io/worldwide-470917/subcontrataley-webscrapper`
- **N jobs**, cada uno con `--command=python --args=*_cloudrun.py`
- Secrets (usuario/password/token) se configuran una vez en el Job; el update
  solo toca vars base (`--update-env-vars`) y no las pisa

| Job | Script |
|-----|--------|
| `subcontrataley-libro-asistencia` | `libro_asistencia_cloudrun.py` |
| `subcontrataley-ingreso-trabajadores` | `ingreso_trabajadores_cloudrun.py` |
| `subcontrataley-ingreso-trabajadores-manual` | `ingreso_trabajadores_cloudrun.py` (on-demand; **sin scheduler**) |
| `subcontrataley-liquidaciones` | `liquidaciones_cloudrun.py` |
| `subcontrataley-pagos-afp-afc` | `pagos_afp_afc_cloudrun.py` |
| `subcontrataley-pagos-isapre-fonasa` | `pagos_isapre_fonasa_cloudrun.py` |
| `subcontrataley-pagos-mutualidades` | `pagos_mutualidades_cloudrun.py` |
| `subcontrataley-pagos-cajas` | `pagos_cajas_compensacion_cloudrun.py` |
| `subcontrataley-documentos-trabajador` | `documentos_trabajador_cloudrun.py` |
| `subcontrataley-auditor` | `auditor_cloudrun.py` (ver sección Auditor; deploy aparte) |

### Opción 1: Cloud Build desde Git (recomendado)

Igual que `cargas_documentos_instalaciones_webscrapper`: push a `main` → build + update de jobs.

1. Repo GitHub (ej. `wwdiegovarela/subcontrataley_webscrapper`)
2. En [Cloud Build Triggers](https://console.cloud.google.com/cloud-build/triggers?project=worldwide-470917):
   - **CREATE TRIGGER**
   - **Nombre:** `deploy-subcontrataley-jobs`
   - **Event:** Push to a branch
   - **Branch:** `^main$`
   - **Configuration:** Cloud Build configuration file
   - **Location:** `cloudbuild.yaml`
3. Primera vez: configurar secrets en cada Job (ver abajo). Los siguientes deploys no los pisan.

```bash
cd subcontrataley_webscrapper
git push origin main
# o manual:
gcloud builds submit --config=cloudbuild.yaml .
```

### Opción 2: deploy_jobs.sh

```bash
cd subcontrataley_webscrapper
bash deploy_jobs.sh
```

### Secrets (una vez)

```bash
gcloud run jobs update subcontrataley-libro-asistencia --region=us-east1 \
  --update-env-vars="SUBCONTRATALEY_USERNAME=USER,SUBCONTRATALEY_PASSWORD=PASS"

gcloud run jobs update subcontrataley-ingreso-trabajadores --region=us-east1 \
  --update-env-vars="SUBCONTRATALEY_USERNAME=USER,SUBCONTRATALEY_PASSWORD=PASS,TOKEN_CR_CONTRATOS=TOKEN"

# Misma credenciales en el job manual (INGRESO_MODO=manual ya lo setea cloudbuild):
gcloud run jobs update subcontrataley-ingreso-trabajadores-manual --region=us-east1 \
  --update-env-vars="SUBCONTRATALEY_USERNAME=USER,SUBCONTRATALEY_PASSWORD=PASS,TOKEN_CR_CONTRATOS=TOKEN,INGRESO_MODO=manual"
```

### Ejecutar

```bash
gcloud run jobs execute subcontrataley-libro-asistencia --region=us-east1
gcloud run jobs execute subcontrataley-ingreso-trabajadores --region=us-east1
gcloud run jobs execute subcontrataley-documentos-trabajador --region=us-east1
```

### Ingreso on-demand (lista de RUTs)

Job `subcontrataley-ingreso-trabajadores-manual` (misma imagen; **sin scheduler**).
Si `INGRESO_RUTS` viene vacío con `INGRESO_MODO=manual`, el proceso aborta.

Filtros en on-demand: omite RUTs ya en el listado SCL; exige `estado=Activo`;
exige contrato firmado (salvo `INGRESO_IGNORAR_CONTRATO=true`). **No** aplica
asistencia ≥1 día / 30d, corte faena antigua ni filtro Walmart `nombre_fantasia`.

`fecha_ingreso_faena`: primera marca de asistencia ≥ fecha ingreso contrato (BQ);
si no hay marcas, usa la fecha de ingreso BQ/CR.

```bash
# Dry-run (rellena plantilla local; no sube/valida/confirma; loguea filas)
gcloud run jobs execute subcontrataley-ingreso-trabajadores-manual --region=us-east1 \
  --update-env-vars=INGRESO_RUTS=12345678-9,87654321,DRY_RUN=true

# Carga real
gcloud run jobs execute subcontrataley-ingreso-trabajadores-manual --region=us-east1 \
  --update-env-vars=INGRESO_RUTS=12345678-9,87654321,DRY_RUN=false

# Opcional: no exigir contrato firmado
gcloud run jobs execute subcontrataley-ingreso-trabajadores-manual --region=us-east1 \
  --update-env-vars=INGRESO_RUTS=12345678-9,INGRESO_IGNORAR_CONTRATO=true,DRY_RUN=true
```

RUTs aceptados en `INGRESO_RUTS` (CSV): cuerpo `12345678`, con guión `12345678-9`,
o DV pegado `123456789` → se normalizan a cuerpo.

Documentos vigentes del trabajador: **misma navegación/XPaths** que
liquidaciones/pagos (`llegar_a_cargar_plantillas` / `liquidaciones.*`); solo
cambia la opción del select Documento (`nombre_ui`). Metadato `NivelCarga.PERSONA`.
**Origen de PDFs pendiente**; proveedor:
`DOCUMENTOS_TRABAJADOR_FUENTE=local|gcs` (+ `DOCUMENTOS_TRABAJADOR_LOCAL_ROOT`).
Filtro: `DOCUMENTOS_TRABAJADOR_CLAVES=...`. Probar: `DRY_RUN=true`.

### Local (simula contenedor)

```bash
HEADLESS=true python libro_asistencia_cloudrun.py
HEADLESS=true python ingreso_trabajadores_cloudrun.py
DRY_RUN=true HEADLESS=true python documentos_trabajador_cloudrun.py
# o pipeline ingreso vía CLI:
python run_flujo.py ingreso_trabajadores_e2e
# un documento vigente:
python run_flujo.py cedulas_identidad
```

**Permisos SA** (`webscrapper@worldwide-470917.iam.gserviceaccount.com`):

- Libro asistencia: `storage.objectViewer` (o similar) en el bucket de documentos
- Ingreso: BigQuery Data Viewer / Job User en `worldwide-470917.cr_reportes`

**Ingreso — pipeline (job programado):** listado SCL → BQ/CR (asistencia + contratos +
faena ≤1 mes + Walmart fantasia) → plantilla vacía fresca → rellenar → validar →
carga masiva. Sin `INGRESO_RUTS` el comportamiento no cambia.

**Ingreso — on-demand:** ver sección anterior. Merge a `main` redeploya **todos**
los jobs existentes (imagen nueva) **más** crea/actualiza el job manual.

## Ramos CLI locales

| CLI | Descripción |
|-----|-------------|
| `liquidaciones` | Liquidaciones de Sueldo |
| `libro_asistencia` | Libro de Asistencia |
| `pagos_afp_afc` | Pagos AFP y AFC |
| `pagos_isapre_fonasa` | Pagos Isapre / FONASA |
| `listado_trabajadores` | Listado finiquitables |
| `ingreso_trabajadores` | Solo subir plantilla ya rellena |
| `ingreso_trabajadores_e2e` | Pipeline completo de ingreso |
| `cedulas_identidad` (y 14 más) | Docs vigentes (mismo flujo plantillas; select distinto) |

```bash
python run_flujo.py --list
python run_flujo.py liquidaciones
```

## Niveles de carga (metadato; misma navegación)

| Nivel | Flujos | Select Documento |
|-------|--------|------------------|
| **FAENA** | liquidaciones, libro, pagos | p.ej. Liquidaciones / Pagos AFP… |
| **PERSONA** | 15 docs vigentes | p.ej. Cédulas de Identidad, Contratos… |

Misma UI: Cargas Masivas → plantillas (`cmsd_*` / `liquidaciones.*`).
Enum: `flows.nivel_carga.NivelCarga`.

## Cargas agrupadas por faena

Libro de Asistencia, Pagos Mutualidades y Pagos Cajas de Compensación usan una
plantilla del portal **por faena** (sin columna RUT). Pipeline común
(`compilar_asistencias.compilar_docs_por_faena(base, FuenteDocsFaena)` + `rellenar_plantilla_asistencias(..., etiqueta=)`; la fuente GCS se parametriza por flujo: `FUENTE_ASISTENCIA` y `pagos_config.fuente_por_faena(cfg)`):

1. Descargar la plantilla de **Liquidaciones de Sueldo** (base: RUT → faena).
2. Por faena, bajar de GCS el PDF de cada RUT y fusionarlos en 1 PDF:
   `{faena_slug}_{Etiqueta}_{mes año}.pdf`
   - Libro de Asistencia: `Trabajadores/{rut}/Asistencia/{mes año}/` (orden del Excel), etiqueta `Asistencia`.
   - Mutualidades / Cajas: `Trabajadores/{rut}/Cotizaciones/{YYYY}/{MM}/` (orden por RUT),
     etiquetas `Mutualidades` / `CajasCompensacion`.
3. Descargar la plantilla propia (por faena) y escribir el PDF en `nombre_de_archivo`
   de la fila de esa faena. RUT sin PDF → `resumen_compilacion.json` y log.
4. Subir Excel + PDFs (respeta `DRY_RUN`).

## GCS — Tres raíces (lectura)

Los flujos que bajan PDFs (`liquidaciones`, `libro_asistencia`, pagos) leen el bucket
`worldwide-documentos-instalaciones` vía `gcs_docs.py`.

Rutas canónicas (personales):

```text
Trabajadores/{rut}/Liquidacion/{mes año}/*.pdf
Trabajadores/{rut}/Transferencia/{mes año}/*.pdf
Trabajadores/{rut}/Asistencia/{mes año}/*.pdf
Trabajadores/{rut}/Cotizaciones/{YYYY}/{MM}/*.pdf
```

Documentos vigentes del trabajador: el layout de origen **aún no está cerrado**;
el flujo lee vía proveedor configurable (`flows/proveedor_documentos_trabajador.py`).


Durante la migración se mantiene dual-read: primero `Trabajadores/`, luego globs
legacy (`{cecos}/{Tipo}/...` o `Industry|Security/{cecos}/...`). Si un RUT tiene
ambos, gana la ruta bajo `Trabajadores/`.

Este repo **no escribe** GCS (solo lista/descarga y sube al portal Subcontrataley).

## Auditor Subcontrataley

Job Cloud Run que, por período (ej. `2026-10`):

1. Obtiene el listado de trabajadores (plantilla Liquidaciones, hoja `Documentos`).
2. Cruza con GCS (`worldwide-documentos-instalaciones`) y BigQuery `app_clientes.documentos_gcs`.
3. En modo `descargar`/`completo`, lanza en **serie** los workflows `documentos-{tipo}` del repo
   `cargas_documentos_instalaciones_webscrapper` con el argumento `objetivo` (F1).
4. Opcionalmente crea certificados de transferencia (líquido > 0 sin transferencia).
5. Sube reporte a `gs://worldwide-documentos-instalaciones/auditoria_subcontrataley/{periodo}/`.

**Dependencia:** PR de fase 1 en `Worldwide-Facility/cargas_documentos_instalaciones_webscrapper`
(variables `DOC_*`, `fuente=lista`, manifiestos en
`…/ejecuciones_dirigidas/{solicitud}/{job}.json`). Sin ese PR mergeado/desplegado,
las descargas dirigidas no aplican el filtro por RUT.

**No incluye Cloud Scheduler** (aún no hay horario). Deploy solo del job:

```bash
bash deploy_auditor.sh          # construye imagen + create/update del job
SKIP_BUILD=1 bash deploy_auditor.sh   # solo actualiza el job
```

### Variables

| Variable | Default | Descripción |
|----------|---------|-------------|
| `AUDITOR_PERIODO` | mes anterior (Santiago) | `YYYY-MM` (ej. `2026-10`) |
| `AUDITOR_MODO` | `dry-run` | `dry-run` (solo reporte/plan) \| `descargar` \| `completo` |
| `AUDITOR_CREAR_TRANSFERENCIAS` | `0` (`1` en `completo`) | Genera/sube certificados de transferencia |
| `AUDITOR_TIPOS` | `liquidacion,transferencia,cotizaciones,asistencia,finiquito` | `contrato` opt-in |
| `AUDITOR_FORZAR` | `0` | Pasa `forzar=1` al objetivo F1 |
| `AUDITOR_INCLUIR_INDUSTRY` | `false` | Cotizaciones siempre `incluir_industry=false` |
| `AUDITOR_SOLICITUD_ID` | auto | Prefijo de manifiestos / reportes |
| `AUDITOR_ABORTAR_SI_OCUPADO` | `0` | Si hay ControlRoll/Previred activo: abortar en vez de esperar |
| `SUBCONTRATALEY_USERNAME` / `PASSWORD` | — | Portal (Secret Manager / env del Job; nunca en código) |

Reglas de cruce: transferencia no se exige si líquido = 0; finiquito solo si
`cr_reclutamiento_empleados` marca Finiquitado en el mes (`estado` + `fecha_finiquito`;
**no** usar `fecha_fin_contrato` de la plantilla). Liquidaciones y asistencias nunca
en paralelo. Un solo `documentos-sync` al final con `SYNC_TIPOS` de lo tocado.

### Ejemplos `gcloud run jobs execute`

```bash
# Solo auditoría + plan (default)
gcloud run jobs execute subcontrataley-auditor --region=us-east1 \
  --update-env-vars="AUDITOR_PERIODO=2026-10,AUDITOR_MODO=dry-run"

# Descargas dirigidas (workflows F1) sin crear transferencias
gcloud run jobs execute subcontrataley-auditor --region=us-east1 \
  --update-env-vars="AUDITOR_PERIODO=2026-10,AUDITOR_MODO=descargar,AUDITOR_CREAR_TRANSFERENCIAS=0"

# Completo: descargas + transferencias + re-auditoría + sync
gcloud run jobs execute subcontrataley-auditor --region=us-east1 \
  --update-env-vars="AUDITOR_PERIODO=2026-10,AUDITOR_MODO=completo,AUDITOR_CREAR_TRANSFERENCIAS=1"
```

Tests unitarios (cruce, líquido 0, finiquitado, plan, argumento workflow):

```bash
python -m pytest tests/test_auditor_cruce.py tests/test_auditor_workflows.py -v
```

## Convención de captura

```text
flujo: liquidaciones
xpath plantilla: /html/body/...
```
