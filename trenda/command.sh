#!/usr/bin/env bash
set -euo pipefail

OUT="${1:-interop_help_all_attempts.txt}"

cmds=(
  interop_aggregate
  interop_dumpbin
  interop_dumptext
  interop_imaging_table
  interop_index-summary
  interop_plot_by_cycle
  interop_plot_by_lane
  interop_plot_flowcell
  interop_plot_qscore_heatmap
  interop_plot_qscore_histogram
  interop_plot_sample_qc
  interop_summary
)

attempts=(
  "--help"
  "-h"
  "help"
  ""       # no args
)

: > "$OUT"

for cmd in "${cmds[@]}"; do
  {
    echo "============================================================"
    echo "COMMAND: $cmd"
    echo "============================================================"

    if ! command -v "$cmd" >/dev/null 2>&1; then
      echo "ERROR: '$cmd' not found in PATH"
      echo
      continue
    fi

    for a in "${attempts[@]}"; do
      echo "------------------------------"
      if [[ -z "$a" ]]; then
        echo "RUN: $cmd (no args)"
        out="$("$cmd" 2>&1 || true)"
      else
        echo "RUN: $cmd $a"
        # shellcheck disable=SC2086
        out="$("$cmd" $a 2>&1 || true)"
      fi
      printf "%s\n" "$out"
      echo
    done
  } | tee -a "$OUT"
done

echo "Wrote: $OUT"
