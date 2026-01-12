#!/usr/bin/env bash

# MarsGenLab pipeline wrapper
#
# Usage:
#   run_pipeline_wrapper.sh POOL_ID PIPELINE_TYPE
#
# Behavior:
# - Constructs the samplesheet path as: ${SAMPLESHEETS_ROOT}/${POOL_ID}.hpc.csv
# - Maps PIPELINE_TYPE -> analyse_cmd list (can override via ANALYSE_CMDS env)
# - Builds and executes the pipeline command (configurable via PIPELINE_CMD)
#
# Environment variables (override to suit your HPC env):
# - SAMPLESHEETS_ROOT   Default: /data/samplesheets
# - PIPELINE_CMD        Default: "perl 9.scripts/0.pipeline/pipeline.pl"
# - ANALYSE_CMDS        If set, overrides the derived analyse_cmd set
# - DRY_RUN             If set (non-empty), prints the command and exits 0
# - SUBMIT_WITH_SBATCH  If set (non-empty), submits via sbatch instead of running directly
# - SBATCH_ARGS         Extra args for sbatch (e.g., "-A proj -p short -t 04:00:00")
# - LOG_DIR             Where to write job logs when using sbatch (default: ./logs)
#
set -euo pipefail

POOL_ID="${1:-}"
PIPELINE_TYPE="${2:-}"

if [[ -z "${POOL_ID}" || -z "${PIPELINE_TYPE}" ]]; then
  echo "Usage: $0 POOL_ID PIPELINE_TYPE" >&2
  exit 64
fi

SAMPLESHEETS_ROOT="${SAMPLESHEETS_ROOT:-/data/samplesheets}"
SHEET="${SAMPLESHEETS_ROOT}/${POOL_ID}.hpc.csv"

if [[ ! -f "${SHEET}" ]]; then
  echo "ERROR: samplesheet not found: ${SHEET}" >&2
  exit 66
fi

# Derive analyse_cmd if not provided via env
if [[ -n "${ANALYSE_CMDS:-}" ]]; then
  ANALYSE="${ANALYSE_CMDS}"
else
  # Default mapping; adjust to match your pipeline stages
  case "${PIPELINE_TYPE}" in
    Somatic)
      ANALYSE="demultiplex,snv,cnv,sv,reporting,qc,multiqc"
      ;;
    cfDNA)
      ANALYSE="demultiplex,snv,reporting,qc,multiqc"
      ;;
    RNA)
      ANALYSE="demultiplex,sv,reporting,qc,multiqc"
      ;;
    Germline)
      ANALYSE="demultiplex,snv,reporting,qc,multiqc"
      ;;
    Mixed)
      ANALYSE="demultiplex,snv,cnv,sv,reporting,qc,multiqc"
      ;;
    *)
      echo "WARN: Unknown PIPELINE_TYPE='${PIPELINE_TYPE}', using full set" >&2
      ANALYSE="demultiplex,snv,cnv,sv,reporting,qc,multiqc"
      ;;
  esac
fi

PIPELINE_CMD="${PIPELINE_CMD:-perl 9.scripts/0.pipeline/pipeline.pl}"
CMD=( ${PIPELINE_CMD} --analyse_cmd "${ANALYSE}" --samplesheet "${SHEET}" )

echo "POOL_ID            : ${POOL_ID}"
echo "PIPELINE_TYPE      : ${PIPELINE_TYPE}"
echo "SAMPLESHEET        : ${SHEET}"
echo "ANALYSE_CMDS       : ${ANALYSE}"
echo "PIPELINE_CMD       : ${PIPELINE_CMD}"

if [[ -n "${DRY_RUN:-}" ]]; then
  echo "DRY_RUN set; would run: ${CMD[*]}"
  exit 0
fi

if [[ -n "${SUBMIT_WITH_SBATCH:-}" ]]; then
  # Submit via sbatch, writing a simple job script
  LOG_DIR="${LOG_DIR:-./logs}"
  mkdir -p "${LOG_DIR}"
  JOB_SCRIPT="$(mktemp -t mgl_job.XXXXXX.sh)"
  chmod +x "${JOB_SCRIPT}"
  cat > "${JOB_SCRIPT}" <<EOF
#!/usr/bin/env bash
set -euo pipefail
echo "[\$(date -Iseconds)] Starting pipeline for ${POOL_ID}"
${PIPELINE_CMD} --analyse_cmd "${ANALYSE}" --samplesheet "${SHEET}"
EOF
  JOB_NAME="MGL_${POOL_ID}"
  echo "Submitting via sbatch as job ${JOB_NAME}"
  sbatch ${SBATCH_ARGS:-} \
    -J "${JOB_NAME}" \
    -o "${LOG_DIR}/${JOB_NAME}.%j.out" \
    -e "${LOG_DIR}/${JOB_NAME}.%j.err" \
    "${JOB_SCRIPT}"
else
  # Run directly (blocking)
  exec "${CMD[@]}"
fi

