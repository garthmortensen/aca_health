# aca_health

TODO: create read only role and have it create on database standup
```sql
-- connect as a superuser or db owner (e.g., etl)
-- psql -h localhost -U postgres -d aca_health

-- role with read-only defaults
create role app_readonly noinherit;
alter role app_readonly set default_transaction_read_only = on;

-- login user for the app
create user reader with login password 'pass';
grant app_readonly to reader;

-- limit access to curated schemas (dw + summary)
grant usage on schema dw to app_readonly;
grant usage on schema summary to app_readonly;

-- existing and future objects
grant select on all tables in schema dw to app_readonly;
grant select on all tables in schema summary to app_readonly;
grant select on all sequences in schema dw to app_readonly;
grant select on all sequences in schema summary to app_readonly;

-- ensure future objects created by dbt user (etl) are visible
alter default privileges for user etl in schema dw grant select on tables to app_readonly;
alter default privileges for user etl in schema summary grant select on tables to app_readonly;
alter default privileges for user etl in schema dw grant select on sequences to app_readonly;
alter default privileges for user etl in schema summary grant select on sequences to app_readonly;

-- harden schema
revoke create on schema dw from app_readonly;
revoke create on schema summary from app_readonly;
```

test that it works

```sql
-- connect as reader
select 1;                       -- should work
create table t(x int);          -- should fail
```

## overview

Create datawarehouse, from raw to semantic layer, to serve as foundation for cost analyzer.

[Data Dictionary](https://garthmortensen.github.io/aca_health/).

## Execution

### 1. Set up Python environment with UV

Create and activate a UV virtual environment:

```bash
# Create virtual environment with Python 3.13
uv venv --python 3.13

# Activate the environment
source .venv/bin/activate

# Install project dependencies
uv pip install -e .
```

This installs all required dependencies including:
- `faker` for generating synthetic data
- `dbt-postgres` for data transformations
- `psycopg[binary]` for database connectivity
- Development tools (ruff, black, sqlfluff)

**Note**: Python 3.13 is required (dbt doesn't support 3.14 yet).

### 2. Generate health insurance seed data

Generate synthetic seed data:

```bash
python scripts/generate_seed_data.py
```

This writes stable-named CSVs to `transform/seeds/` for `dbt seed`:

- `plans`, `providers`, `members`, `enrollments`, `claims` (medical)
- `pharmacy_claims` (pharmacy fills, reversals, and rejects for missing prior authorization), `prior_authorization_requests` (requests for the plan's approval of a drug, with the clinical facts that decided them), `formulary` (drug list with tier and prior authorization policy)

Clinical content comes from `scripts/scenarios.json`: medical scenarios under `generated_comprehensive`, and the `pharmacy` block (formulary, member drug journeys, prior authorization policies) consumed by `scripts/gen_pharmacy.py`. Drug claims live only in `pharmacy_claims`; medical claims no longer carry `RX` rows, so PMPM is not double counted.

### 3. Create database with Podman

Launch Postgres container:

```bash
podman-compose -f infrastructure/docker/docker-compose.yml up -d
```

On first run, this:

- Creates database `aca_health`
- Runs DDL scripts from `infrastructure/sql/ddl/`
- Creates empty `staging.*_raw` tables

### 4. Load and transform with dbt

#### dbt initial setup

Create default profile.

```bash
mkdir -p ~/.dbt
cp transform/profiles/profiles.yml ~/.dbt/profiles.yml
```

```bash
cd transform
```

```bash
# Install dbt package dependencies:
dbt deps

# Load CSV seeds into staging.*_raw tables
dbt seed --full-refresh

# Run transformations (staging → mart → summary)
dbt run

# Run data quality tests
dbt test

# Or run everything at once
dbt build
```

## transform

Use dbt to perform all transformations including stage, star-schema analytics mart, summary tables, data cubes and semantic layer.

### Data Models

Models are organized into the following schemas:

Run snapshots (captures SCD2 changes for members / plans / providers):

```bash
dbt snapshot
```

Build everything (models + tests).

```bash
dbt build
# or separate:
dbt run
dbt test
```

Gen docs:

```bash
dbt docs generate
dbt docs serve  # opens a local web server
```

Produce single-file static docs for GitHub Pages

```bash
python make_static_docs.py
```

Select executions:

```bash
dbt run --select staging

dbt run --select mart
```

`dbt build` is the one command to materialize all layers + tests.

## Tools

- Containerization: Podman 5.6 + podman-compose
- Packaging: uv
- Transform modeling: dbt
- Data QA: dbt_expectations (Great Expectations)
- data creation: faker
- linting: Ruff, SQLFluff

## Schema ERDs

## Staging

```mermaid
erDiagram
  staging_claims_raw ||--o{ staging_members_raw : "member_id"
  staging_claims_raw }o--|| staging_providers_raw : "provider_id"
  staging_claims_raw }o--|| staging_plans_raw : "plan_id"
  staging_enrollments_raw ||--|| staging_members_raw : "member_id"
  staging_enrollments_raw }o--|| staging_plans_raw : "plan_id"
```

- Cardinality marks: `||` (one), `o{` (many optional).

## Mart (curated dims & facts)

```mermaid
erDiagram
  mart_dim_member ||--o{ mart_fct_claim : "member_id"
  mart_dim_provider ||--o{ mart_fct_claim : "provider_id"
  mart_dim_plan ||--o{ mart_fct_claim : "plan_id"
  mart_dim_member ||--o{ mart_fct_enrollment : "member_id"
  mart_dim_plan ||--o{ mart_fct_enrollment : "plan_id"
  mart_dim_date ||--o{ mart_fct_claim : "claim_date"
  mart_dim_date ||--o{ mart_fct_enrollment : "date_span" 
```

## Summary (aggs and cubes)

```mermaid
erDiagram
  mart_fct_claim ||--o{ summary_agg_claims_monthly : "source"
  mart_fct_claim ||--o{ summary_agg_plan_performance_cube : "source"
  mart_fct_claim ||--o{ summary_agg_provider_specialty_monthly_cube : "source"
  mart_fct_claim ||--o{ summary_agg_claims_diagnosis_summary_cube : "source"
  mart_fct_enrollment ||--o{ summary_agg_plan_performance_cube : "enrollment"
  mart_dim_member ||--o{ summary_agg_member_cost_cube : "member_attrs"
  summary_agg_member_cost_cube ||--o{ summary_agg_member_risk_stratification_cube : "derived"
  summary_agg_claims_monthly ||--|| summary_dashboard_summary : "metrics"
  summary_agg_member_cost_cube ||--|| summary_dashboard_summary : "metrics"
  summary_agg_provider_performance ||--|| summary_dashboard_summary : "metrics"
  summary_agg_provider_performance ||--o{ summary_agg_provider_specialty_monthly_cube : "rollup"
```

- `source` edges indicate aggregation lineage.
- `metrics feed` indicates inputs to composite dashboard view.
- `derived` indicates a second-level cube built from a first-level cube.

## Data Architecture & Materialization Strategy

The data warehouse follows a modern ELT pattern with dbt-native seed loading and different materialization strategies based on data characteristics:

```text
SEEDS (CSV)       STAGING           SNAPSHOTS            DIMENSIONS           FACTS
──────────        ─────────         ──────────           ──────────           ─────────
members.csv    ─► members_raw    ─► member_snapshot   ─► dim_member    ────┐
(dbt seed)        (TABLE)           (SCD2 table)         (VIEW)              │
                                                                             │
plans.csv      ─► plans_raw      ─► plan_snapshot     ─► dim_plan      ────┤
(dbt seed)        (TABLE)           (SCD2 table)         (VIEW)              │
                                                                             │
providers.csv  ─► providers_raw  ─► provider_snapshot ─► dim_provider  ────┤  fct_claim
(dbt seed)        (TABLE)           (SCD2 table)         (VIEW)              ├─► (INCREMENTAL)
                                                                             │
claims.csv     ─► claims_raw     ──────────────────────────────────────────┤
(dbt seed)        (TABLE)                                                    │
                                                                             │
enrollments.csv─► enrollments_raw ─────────────────────────────────────────┤  fct_enrollment
(dbt seed)        (TABLE)                                                    └─► (INCREMENTAL)

generate_series() ──────────────────────────────────► dim_date ──────────┘
(SQL function)                                         (TABLE)
```

### Materialization Types

| Layer | Type | Strategy | Rationale |
|-------|------|----------|-----------|
| **Seeds** | `table` | dbt seed loads CSVs | Idempotent data loading from source files |
| **Staging** | `view` | Deduplicate and clean | Lightweight transformation layer |
| **Facts** | `incremental` | Append new records only | High-volume transactional data |
| **Business Dimensions** | `view` | Current records from snapshots | Change tracking with clean interface |
| **Reference Dimensions** | `table` | Static lookup data | Performance for heavily-joined reference data |
| **Snapshots** | `snapshot` | SCD2 history tracking | Preserve full change history |

### Benefits

- **Simplicity**: dbt seed provides idempotent CSV loading without custom Python
- **Lineage**: Full data lineage visible in dbt docs (seeds → staging → marts)
- **Performance**: Facts materialized as tables for fast aggregations
- **Flexibility**: Dimensions as views enable easy current vs. historical queries  
- **Efficiency**: Incremental loading processes only new/changed data
- **Auditability**: Full change history preserved in snapshot tables

## End-to-end local workflow

The diagram shows: generate seeds → start Postgres → load with dbt seed → build/test with dbt → docs.

```mermaid
flowchart TD
  A["Generate Seed Data (Python)"] -->|writes CSVs| B["data/seeds/*.csv"]
  click A href "scripts/generate_seed_data.py" _self
  click B href "data/seeds/" _self

  B --> C{"Podman up?"}
  C -- "No" --> D["Start Postgres\n(podman-compose up -d)"]
  C -- "Yes" --> E["DB Healthy"]
  D --> E
  click D href "infrastructure/docker/docker-compose.yml" _self

  E --> F["Apply DDL on init\n(/infrastructure/sql/ddl)"]
  click F href "infrastructure/sql/ddl/01_staging_schema.sql" _self

  F --> G["dbt seed\n(loads CSVs into staging.*_raw)"]
  G --> H["dbt run\n(staging → dims/facts → summary)"]
  H --> I["dbt test\n(quality checks)"]
  I --> J["dbt docs generate\n+ serve (optional)"]
```

### Typical commands

```bash
# 1. Set up Python environment (first time only)
uv venv --python 3.13
source .venv/bin/activate
uv pip install -e .

# 2. Generate synthetic seeds (creates timestamped + stable-named CSVs)
python scripts/generate_seed_data.py

# 3. Start Postgres (first run applies DDL automatically)
podman-compose -f infrastructure/docker/docker-compose.yml up -d

# 4. Build and validate with dbt
cd transform

# Option A: All-in-one command
dbt build

# Option B: Step-by-step
dbt seed --full-refresh  # Load CSVs into staging tables
dbt snapshot            # Capture SCD2 changes
dbt run                 # Run transformations
dbt test                # Run data quality tests
dbt docs generate       # Generate documentation (optional)
dbt docs serve          # Serve docs locally (optional)
```

## dbt profile setup

dbt looks for `~/.dbt/profiles.yml` by default. This repo includes a working profile at `transform/profiles/profiles.yml` named `aca_health` (matching `profile:` in `transform/dbt_project.yml`).

Set it up once globally:

```bash
mkdir -p ~/.dbt
cp transform/profiles/profiles.yml ~/.dbt/profiles.yml
```

Validate the profile and connection:

```bash
cd transform
dbt debug
```

## pharmacy benefit demo

`pbm/` (pharmacy benefit management) holds an AI-assisted prior authorization review built on this warehouse. A prior authorization is the plan's approval that a prescriber must get before certain drugs are covered. The policy lives in `pbm/config.yaml`; Claude reads the clinical note and extracts the facts the policy asks about; clear cases are approved by the system with a paper trail, and unclear or failing cases go to a nurse practitioner in a Streamlit dashboard. `pbm/data/` holds synthetic notes and the outputs of the first-pass pipeline (archived on branch `archive/pbm-v1`).

Live reviewer dashboard: https://acahealth-rx-pa.streamlit.app/

## post-discharge next steps demo

`next_step/` helps a transitional care nurse decide whom to call after a hospital discharge, and what to do on the call. A logistic regression ranks the day's discharges by 30-day readmission risk into a call list. Ahead of the shift, a Claude agent reads each member's claims and pharmacy fills from the warehouse and drafts next steps with evidence. The nurse edits or drops each step, makes the call, and records whether it was needed, and that answer becomes a label for retraining the model. Calls only add care, so a misranked member costs a missed or wasted call, not a denial. See `next_step/README.md`.

Live nurse app: https://acahealth-next-step.streamlit.app/
