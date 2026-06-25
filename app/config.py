"""
App configuration

Teaching note:
- Keep one config module for all environments.
- Environment-specific values live in env files:
  - `docker/app.env.local` for local UI development
  - `docker/app.env` for production deploys
- In larger projects, consider pydantic-settings for stronger validation.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
try:
    # Load .env early so app picks up DATABASE_URL, SECRET_KEY
    from dotenv import load_dotenv  # type: ignore
    load_dotenv()
except Exception:
    pass


def normalize_db_url(url: str) -> str:
    """
    Accept psql-friendly URLs (postgresql://...) by converting to the SQLAlchemy
    psycopg v3 driver URL (postgresql+psycopg://...). If a driver is already
    specified (e.g., postgresql+psycopg://), leave as-is.
    """
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def normalize_root_path(path: str) -> str:
    """Normalize optional ASGI root_path.

    Accepts blank, "/MGL", or "MGL", and returns either "" or "/MGL".
    """
    p = (path or "").strip()
    if not p or p == "/":
        return ""
    if not p.startswith("/"):
        p = "/" + p
    return p.rstrip("/")


@dataclass(frozen=True)
class Settings:
    # Logical environment label (`local`, `prod`, etc.) for diagnostics/UI.
    app_env: str = os.getenv("APP_ENV", "local")
    # Optional URL prefix when app is deployed behind a reverse proxy subpath.
    # Example: "/MGL" in production, blank locally.
    root_path: str = normalize_root_path(os.getenv("ROOT_PATH", ""))

    # Example: postgresql+psycopg://user:pass@localhost:5432/mdx
    database_url: str = normalize_db_url(
        os.getenv(
            "DATABASE_URL",
            # Local fallback if DATABASE_URL is missing.
            "postgresql:///mdx?host=/tmp",
        )
    )
    # Secret for signing session cookies (Starlette SessionMiddleware)
    secret_key: str = os.getenv("SECRET_KEY", "dev-insecure-change-me")
    # Whether to echo SQL in logs (useful during development)
    sql_echo: bool = os.getenv("SQL_ECHO", "false").lower() == "true"
    # Simple API key for API endpoints (must be explicitly configured).
    api_key: str = os.getenv("API_KEY", "")
    # Roots for file-based imports (server-side)
    multiqc_root: str = os.getenv("MULTIQC_ROOT", "MultiQC_data")
    qc_coverage_root: str = os.getenv("QC_COVERAGE_ROOT", "qc-coverage-data")
    # Samplesheets root for server-side samplesheet import via API
    samplesheets_root: str = os.getenv("SAMPLESHEETS_ROOT", "/data/samplesheets")
    # Illumina InterOp run folders root (mounted inside container)
    # Teaching note: this is where InterOp files (e.g., InterOp/, RunInfo.xml) live.
    # For local development we often keep these under a project-relative "runs/" folder.
    interop_root: str = os.getenv("INTEROP_ROOT", "runs")
    # TrendA generated report root.
    # Teaching note:
    # - TrendA's extraction pipeline writes static HTML pages plus a tidy CSV.
    # - MarsGenLab serves the generated HTML pages behind the usual auth layer
    #   while keeping the TrendA source and output in this repository.
    # - Docker images copy ./trenda to /app/trenda; direct local runs can use
    #   the project-relative ./trenda folder.
    trenda_root: str = os.getenv("TRENDA_ROOT", "trenda")

    # Background watcher for run completion
    # Teaching note: watcher checks for RTAComplete.txt in run folders and, when found,
    # triggers InterOp import and advances status to 'pipeline'.
    runs_watch_enabled: bool = os.getenv("RUNS_WATCH_ENABLED", "true").lower() == "true"
    runs_watch_root: str = os.getenv("RUNS_WATCH_ROOT", "runs")
    # Default lowered to 10s to ease local testing; set env to override in prod
    runs_watch_interval_seconds: int = int(os.getenv("RUNS_WATCH_INTERVAL_SECONDS", "10"))

    # Remote submission (optional)
    remote_enabled: bool = os.getenv("REMOTE_SUBMIT_ENABLED", "false").lower() == "true"
    remote_host: str = os.getenv("REMOTE_SSH_HOST", "")
    remote_port: int = int(os.getenv("REMOTE_SSH_PORT", "22"))
    remote_user: str = os.getenv("REMOTE_SSH_USER", "")
    remote_password: str = os.getenv("REMOTE_SSH_PASSWORD", "")
    # SSH timeouts for remote submission/execution. Defaults are intentionally generous
    # for busy schedulers and wrapper startup latency.
    remote_connect_timeout_seconds: int = int(os.getenv("REMOTE_SSH_CONNECT_TIMEOUT_SECONDS", "300"))
    remote_command_timeout_seconds: int = int(os.getenv("REMOTE_SSH_COMMAND_TIMEOUT_SECONDS", "300"))
    # Absolute path of the pipeline wrapper script on the remote host
    # The app will invoke this over SSH with: python3 <REMOTE_SCRIPT_PATH> <POOL_ID> <PIPELINE_TYPE>
    remote_script_path: str = os.getenv(
        "REMOTE_SCRIPT_PATH",
        "/mnt/software/5.git_repos/MGL_wrappers/run_pipeline_wrapper.py",
    )
    # Python interpreter to use on the remote host when invoking the wrapper
    remote_python_cmd: str = os.getenv("REMOTE_PYTHON", "python3")
    # Path to the technical reports script on the remote host (host system with Apptainer)      
    remote_tech_reports_script: str = os.getenv(
        "REMOTE_TECH_REPORTS_SCRIPT_PATH",
        "",
    )


    # Optional: a distinct SSH host specifically for running the tech reports script
    # If provided, Process Pool will prefer these values to execute the script on
    # a separate host (e.g., the web server with Apptainer installed).
    remote_webserver_host: str = os.getenv("REMOTE_SSH_WEBSERVER_HOST", "")
    remote_webserver_port: int = int(os.getenv("REMOTE_SSH_WEBSERVER_PORT", "22"))
    remote_webserver_user: str = os.getenv("REMOTE_SSH_WEBSERVER_USER", "")
    remote_webserver_password: str = os.getenv("REMOTE_SSH_WEBSERVER_PASSWORD", "")
    remote_webserver_python_cmd: str = os.getenv("REMOTE_WEBSERVER_PYTHON", "python3")
    # Path to the technical reports script on the remote host (host system with Apptainer)
    remote_webserver_tech_reports_script: str = os.getenv(
        "REMOTE_WEBSERVER_TECH_REPORTS_SCRIPT_PATH",
        "",
    )

    # Technical sample transfer (remote SSH wrapper around sbatch)
    # Teaching note:
    # - MarsGenLab derives the origin split from technical sample vpannels.
    # - Each origin writes into its own configured remote root, with the pool
    #   code appended as a final directory component by the caller.
    tech_transfer_enabled: bool = os.getenv("TECH_TRANSFER_ENABLED", "false").lower() == "true"
    tech_transfer_host: str = os.getenv("TECH_TRANSFER_SSH_HOST", "")
    tech_transfer_port: int = int(os.getenv("TECH_TRANSFER_SSH_PORT", "22"))
    tech_transfer_user: str = os.getenv("TECH_TRANSFER_SSH_USER", "")
    tech_transfer_password: str = os.getenv("TECH_TRANSFER_SSH_PASSWORD", "")
    tech_transfer_python_cmd: str = os.getenv("TECH_TRANSFER_PYTHON", "python3")
    tech_transfer_script_path: str = os.getenv("TECH_TRANSFER_SCRIPT_PATH", "")
    tech_transfer_gosh_remote_dir: str = os.getenv("TECH_TRANSFER_GOSH_REMOTE_DIR", "")
    tech_transfer_barts_remote_dir: str = os.getenv("TECH_TRANSFER_BARTS_REMOTE_DIR", "")
    tech_transfer_gosh_command: str = os.getenv("TECH_TRANSFER_GOSH_COMMAND", "")
    tech_transfer_barts_command: str = os.getenv("TECH_TRANSFER_BARTS_COMMAND", "")
    tech_transfer_ack_suffix: str = os.getenv("TECH_TRANSFER_ACK_SUFFIX", ".status.txt")
    tech_transfer_poll_interval_seconds: int = int(os.getenv("TECH_TRANSFER_POLL_INTERVAL_SECONDS", "10"))
    tech_transfer_poll_timeout_seconds: int = int(os.getenv("TECH_TRANSFER_POLL_TIMEOUT_SECONDS", "300"))

    # Pipeline completion watcher (remote SLURM queue)
    # Teaching note: checks the remote queue for jobs matching a pattern and
    # advances pools in 'pipeline' to 'completed' when no matching jobs remain.
    pipeline_watch_enabled: bool = os.getenv("PIPELINE_WATCH_ENABLED", "true").lower() == "true"
    pipeline_watch_interval_seconds: int = int(os.getenv("PIPELINE_WATCH_INTERVAL_SECONDS", "60"))
    # Minimum seconds between MultiQC submission attempts for the same pool.
    # Prevents duplicate submits when queue visibility lags or retries are active.
    pipeline_watch_multiqc_retry_seconds: int = int(os.getenv("PIPELINE_WATCH_MULTIQC_RETRY_SECONDS", "600"))
    # After a MultiQC submit, wait this long before re-evaluating import/resubmit
    # to allow scheduler + filesystem propagation.
    pipeline_watch_multiqc_check_seconds: int = int(os.getenv("PIPELINE_WATCH_MULTIQC_CHECK_SECONDS", "300"))
    # Number of allowed re-submissions after the initial MultiQC submit.
    # Example: 2 => at most 3 total submissions (1 initial + 2 retries).
    pipeline_watch_multiqc_max_resubmits: int = int(os.getenv("PIPELINE_WATCH_MULTIQC_MAX_RESUBMITS", "2"))
    # Cooldown for repeated terminal watcher audit events (e.g. max retries reached)
    # to prevent per-interval audit log spam.
    pipeline_watch_exhausted_audit_repeat_seconds: int = int(
        os.getenv("PIPELINE_WATCH_EXHAUSTED_AUDIT_REPEAT_SECONDS", "3600")
    )

    # Sample completion watcher (SSH squeue)
    samples_watch_enabled: bool = os.getenv("SAMPLES_WATCH_ENABLED", "true").lower() == "true"
    samples_watch_interval_seconds: int = int(os.getenv("SAMPLES_WATCH_INTERVAL_SECONDS", "60"))
    # Delay sample completion checks after pool enters 'pipeline' to avoid
    # false-complete during remote queue submission lag.
    samples_watch_pipeline_grace_seconds: int = int(os.getenv("SAMPLES_WATCH_PIPELINE_GRACE_SECONDS", "300"))

    # Report output root (parent of 001.reports)
    report_formatter_root: str = os.getenv("REPORT_FORMATTER_ROOT", "/data")

    # Resources root (BEDs and other static assay files)
    resources_root: str = os.getenv("RESOURCES_LOCATION", "/app/7.resources")

    # Analysis output root for pipeline-prep artifacts (e.g., genelist files)
    # Default under /data to align with container mounts; override via ANALYSIS_ROOT.
    analysis_root: str = os.getenv("ANALYSIS_ROOT", "/data/3.analysis")

    # External MultiQC viewer base URL (served by external reporter, not this app)
    # Example: https://marsgenreporter.icr.ac.uk/sulley-data
    # Final link per pool: <BASE>/<Pool_ID>/Stats/MultiQC/<Pool_ID>.multiqc.report.html
    external_multiqc_base_url: str = os.getenv(
        "EXTERNAL_MQC_BASE_URL",
        "https://marsgenreporter.icr.ac.uk/sulley-data",
    )

    # External Reporter API (germline import)
    # Teaching note:
    # - These control the importer that sends completed germline runs to the
    #   external reporting application. Dry-run writes the constructed JSON to
    #   a file under 001.reports/<Pool>/imports/ without performing the POST.
    germline_import_enabled: bool = os.getenv("GERMLINE_IMPORT_ENABLED", "true").lower() == "true"
    # Optional: enable somatic imports to the same external API (runs alongside tech reports)
    somatic_import_enabled: bool = os.getenv("SOMATIC_IMPORT_ENABLED", "true").lower() == "true"
    # Optional: enable cfDNA imports to the same external API (API export only, no report generation)
    cfdna_import_enabled: bool = os.getenv("CFDNA_IMPORT_ENABLED", "true").lower() == "true"
    # Optional: enable Mixed imports to the same external API
    mixed_import_enabled: bool = os.getenv("MIXED_IMPORT_ENABLED", "true").lower() == "true"
    external_api_base_url: str = os.getenv(
        "EXTERNAL_API_BASE_URL",
        "",
    )
    external_api_username: str = os.getenv("EXTERNAL_API_USER", "mgl@icr.ac.uk")
    external_api_password: str = os.getenv("EXTERNAL_API_PASSWORD", "MarsGenLab2026")
    external_api_timeout_seconds: int = int(os.getenv("EXTERNAL_API_TIMEOUT_SECONDS", "20"))
    external_api_dry_run: bool = os.getenv("EXTERNAL_API_DRY_RUN", "false").lower() == "true"
    # When true, still call external /add_new_run but append ?dry_run=true so the
    # external API validates and rolls back server-side.
    # Teaching note:
    # - This is distinct from EXTERNAL_API_DRY_RUN, which keeps the call local-only
    #   in our app and does not contact the external API at all.
    external_api_call_with_dry_run: bool = os.getenv("EXTERNAL_API_CALL_WITH_DRY_RUN", "false").lower() == "true"
    # sample-mcodes lookup during samplesheet uploads (Somatic/Germline only).
    # Uses the same Reporter API auth credentials as external imports.
    mcodes_lookup_enabled: bool = os.getenv("MCODES_LOOKUP_ENABLED", "true").lower() == "true"
    mcodes_endpoint_path: str = os.getenv("MCODES_ENDPOINT_PATH", "/samples")
    mcodes_timeout_seconds: int = int(os.getenv("MCODES_TIMEOUT_SECONDS", "10"))
    # Constant mappings required by the external API
    germline_import_pipeline_value: str = os.getenv("GERMLINE_IMPORT_PIPELINE_VALUE", "fullanalysis")
    somatic_import_pipeline_value: str = os.getenv("SOMATIC_IMPORT_PIPELINE_VALUE", "fullanalysis")
    cfdna_import_pipeline_value: str = os.getenv("CFDNA_IMPORT_PIPELINE_VALUE", "fullanalysis")
    mixed_import_pipeline_value: str = os.getenv("MIXED_IMPORT_PIPELINE_VALUE", "fullanalysis")
    external_panel_id: int = int(os.getenv("EXTERNAL_PANEL_ID", "11"))
    external_analysed_value: int = int(os.getenv("EXTERNAL_ANALYSED_VALUE", "1000"))


def get_settings() -> Settings:
    return Settings()
