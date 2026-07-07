from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
from types import SimpleNamespace

from app.templates import _fmt_home_pool_search_text, _last_run_search_terms


def test_home_pool_search_text_keeps_general_fields_separate_from_dates() -> None:
    text = _fmt_home_pool_search_text(
        {
            "pool_code": "Pool_20260042",
            "status": "completed",
            "pipeline": "somatic",
            "run_folder_id": "RUN-FOLDER-42",
            "last_run_at": datetime(2026, 7, 1, 14, 30, tzinfo=timezone.utc),
        }
    )

    assert "pool_20260042" in text
    assert "completed" in text
    assert "somatic" in text
    assert "run-folder-42" in text
    assert "2026-07-01" not in text


def test_last_run_search_terms_include_common_date_formats() -> None:
    text = _last_run_search_terms(datetime(2026, 7, 1, 14, 30, tzinfo=timezone.utc))

    assert "2026-07-01 14:30" in text
    assert "2026-07-01" in text
    assert "01/07/2026" in text
    assert "01-07-2026" in text
    assert "1/7/2026" in text
    assert "1/7/26" in text


def test_home_pool_search_text_accepts_object_rows_and_iso_strings() -> None:
    row = SimpleNamespace(
        pool_code="Pool_20260043",
        status="pipeline",
        pipeline="germline",
        run_folder_id="RUN-FOLDER-43",
        last_run_at="2026-07-02T09:15:00+00:00",
    )

    text = _fmt_home_pool_search_text(row)
    date_text = _last_run_search_terms(row.last_run_at)

    assert "pool_20260043" in text
    assert "2026-07-02t09:15:00+00:00" not in text
    assert "2026-07-02t09:15:00+00:00" in date_text
    assert "2026-07-02 09:15" in date_text
    assert "02/07/2026" in date_text


def test_last_run_search_terms_preserves_unparseable_raw_values() -> None:
    assert _last_run_search_terms("pending import") == "pending import"


def test_home_template_has_separate_last_run_search_bucket() -> None:
    template_text = (Path(__file__).resolve().parents[1] / "templates" / "home.html").read_text(encoding="utf-8")

    assert 'data-search="{{ p|home_pool_search_text }}"' in template_text
    assert 'data-last-search="{{ p.last_run_at|last_run_search_terms }}"' in template_text
    assert "function isDateLikePoolSearch" in template_text
    assert "function poolRowMatchesSearch" in template_text


def test_home_template_has_separate_visible_and_all_plot_actions() -> None:
    template_text = (Path(__file__).resolve().parents[1] / "templates" / "home.html").read_text(encoding="utf-8")

    assert "Plot visible" in template_text
    assert 'id="home-plot-visible"' in template_text
    assert "Plot all data" in template_text
    assert 'id="home-plot-all-data"' in template_text
    assert "function setVisiblePoolChecks" in template_text
    assert "checkbox.checked = checked && !row.hidden" in template_text
    assert "plotVisibleBtn.click()" in template_text
    assert "plotAllBtn" not in template_text


def test_home_template_exports_selected_trenda_metrics() -> None:
    template_text = (Path(__file__).resolve().parents[1] / "templates" / "home.html").read_text(encoding="utf-8")

    assert "Export selected" in template_text
    assert 'id="home-export-selected"' in template_text
    assert "const exportSelectedBtn = document.getElementById('home-export-selected')" in template_text
    assert "function currentSelectedTrendRows" in template_text
    assert "function exportSelectedMetrics" in template_text
    assert "const columns = [" in template_text
    assert "['Machine', 'machine']" in template_text
    assert "['Pool ID', 'pool_id']" in template_text
    assert "...trendMetrics.map((metric) => [metric, metric])" in template_text
    assert "marsgenlab-trenda-selected-${activeMachine}-${dateStamp}.csv" in template_text
    assert "exportSelectedBtn.addEventListener('click', exportSelectedMetrics)" in template_text


def test_home_trenda_legend_shows_mean_without_high_entry() -> None:
    template_text = (Path(__file__).resolve().parents[1] / "templates" / "home.html").read_text(encoding="utf-8")

    assert "Teal: within range" in template_text
    assert "Purple: low" in template_text
    assert "Blue dotted line: mean" in template_text
    assert "Blue: high" not in template_text
    assert "Circle: standard Pool ID format (`Pool_XXXX`)" in template_text
    assert "Diamond: non-standard Pool ID format" in template_text


def test_pool_detail_reads_pf_displays_percent() -> None:
    template_text = (Path(__file__).resolve().parents[1] / "templates" / "pool_detail.html").read_text(encoding="utf-8")

    assert "<th>Reads PF%</th>" in template_text
    assert "{{ (ln.pf_percent|float)|round(2) ~ '%' if ln.pf_percent is not none else '—' }}" in template_text
    assert "{{ (ln.reads_pf|float)|round(2) if ln.reads_pf is not none else '—' }}" not in template_text


def test_home_q30_plot_uses_static_acceptance_threshold() -> None:
    template_text = (Path(__file__).resolve().parents[1] / "templates" / "home.html").read_text(encoding="utf-8")

    assert "const HOME_Q30_METRIC = '% >= Q30'" in template_text
    assert "const HOME_Q30_ACCEPTANCE_MIN = 85" in template_text
    assert "function isQ30Metric" in template_text
    assert "function q30Passes" in template_text
    assert "numeric > HOME_Q30_ACCEPTANCE_MIN" in template_text
    assert "const HOME_READ_PF_METRIC = '% Read Pf'" in template_text
    assert "const HOME_READ_PF_SOURCE_METRIC = 'Reads PF%'" in template_text
    assert "const HOME_READ_PF_ACCEPTANCE_MIN = 75" in template_text
    assert "function isReadPfMetric" in template_text
    assert "function readPfPasses" in template_text
    assert "function metricValue" in template_text
    assert "function applyStaticQ30Layout" in template_text
    assert "function applyStaticReadPfLayout" in template_text
    assert "function applyStaticLowerBoundPercentLayout" in template_text
    assert "Acceptance > ${acceptanceMin}%" in template_text
    assert "label: 'Mean'" in template_text
    assert "color: '#0072B2'" in template_text
    assert "const distance = Math.abs(n * sd);" in template_text
    assert "const label = `${n > 0 ? '+' : '-'}${distance.toFixed(2)} from cutoff: ${val.toFixed(2)}`;" in template_text
    assert "const isMeanLabel = String(l.label || '').startsWith('Mean');" in template_text
    assert "if (l.label && !isMeanLabel)" in template_text
    assert "x: isMeanLabel ? 1.12 : 1.01" not in template_text
    assert "yshift: isMeanLabel ? -18 : 0" not in template_text
    assert "color: '#0f172a'" in template_text
    assert "dash: 'solid'" in template_text
    assert "y1: acceptanceMin" in template_text
    assert "y0: acceptanceMin" in template_text
    assert "fillcolor: '#CC79A7'" in template_text
    assert "fillcolor: '#009E73'" in template_text
    assert "layout.yaxis.range = [Math.max(0, acceptanceMin - 5), 100]" in template_text
    assert "const maxSteps = Math.max(maxBelow, maxAbove)" in template_text
    assert "label: '0%'" not in template_text
    assert "label: '100%'" not in template_text
    assert "const CLINICALLY_VALIDATED_METRICS = new Set" in template_text
    assert "function isClinicallyValidatedMetric(metric)" in template_text
    assert "if (!isQ30Metric(metric) && !isReadPfMetric(metric) && !isYieldGMetric(metric) && mean !== null)" in template_text
    assert "if (isQ30Metric(metric)) return q30Passes(v) ? '#009E73' : '#CC79A7'" in template_text
    assert "if (isReadPfMetric(metric)) return readPfPasses(v) ? '#009E73' : '#CC79A7'" in template_text
    assert "if (!isClinicallyValidatedMetric(metric)) return '#94a3b8'" in template_text
    assert "applyStaticQ30Layout(layout, validAll)" in template_text
    assert "applyStaticReadPfLayout(layout, validAll)" in template_text
    assert "% >= Q30 LJ colours use fixed acceptance: blue &gt;85%, vermillion &le;85%" in template_text


def test_home_error_rate_plot_uses_sd_sized_distance_guides_from_acceptance_cutoff() -> None:
    template_text = (Path(__file__).resolve().parents[1] / "templates" / "home.html").read_text(encoding="utf-8")

    assert "const HOME_ERROR_RATE_METRIC = 'Error Rate'" in template_text
    assert "const HOME_ERROR_RATE_ACCEPTANCE_MAX = 1" in template_text
    assert "const HOME_ERROR_RATE_GUIDE_MAX = 10" in template_text
    assert "const HOME_ERROR_RATE_VISIBLE_MAX = 0.25" in template_text
    assert "const HOME_ERROR_RATE_DISTANCE_STEP" not in template_text
    assert "HOME_ERROR_RATE_ACCEPTANCE_MAX + n * HOME_ERROR_RATE_DISTANCE_STEP" not in template_text
    assert "from cutoff" in template_text
    assert "HOME_ERROR_RATE_ACCEPTANCE_MAX + n * sd" in template_text
    assert "HOME_ERROR_RATE_GUIDE_MAX - HOME_ERROR_RATE_ACCEPTANCE_MAX" in template_text
    assert "val < 0 || val > HOME_ERROR_RATE_GUIDE_MAX" in template_text
    assert "SD from cutoff" not in template_text
    assert "levels.push({ label: 'Mean', val: mean, color: '#0072B2', dash: 'dash', step: 0 });" in template_text
    assert "const distance = Math.abs(n * sd)" in template_text
    assert "distance.toFixed(2)" in template_text
    assert "Math.abs(HOME_ERROR_RATE_ACCEPTANCE_MAX - mean) / sd" not in template_text
    assert "const maxGuideSteps = Math.min(Math.max(12, stepsToAcceptance), 80)" not in template_text
    assert "mean + maxGuideSteps * sd" not in template_text
    assert "if (isErrorRateMetric(metric)) {\n              layout.yaxis.range = [0, HOME_ERROR_RATE_VISIBLE_MAX];\n              layout.yaxis.autorange = false;\n            }" in template_text
    assert "layout.yaxis.autorange = false" in template_text
    assert "yNums.length >= 1 && !isQ30Metric(metric) && !isReadPfMetric(metric) && !isErrorRateMetric(metric)" in template_text

    error_block_start = template_text.index("function applyStaticErrorRateLayout")
    error_block_end = template_text.index("function applyStaticAlignedLayout")
    error_block = template_text[error_block_start:error_block_end]
    assert "fillcolor: '#009E73'" in error_block
    assert "fillcolor: '#CC79A7'" in error_block
    assert "line: { color: '#0f172a', width: 2.4, dash: 'solid' }" in error_block
    assert "const color = '#4B5563'" in template_text
    assert "layout.yaxis.range = [0, HOME_ERROR_RATE_VISIBLE_MAX]" in error_block
    assert "layout.yaxis.autorange = false" in error_block


def test_pool_error_rate_plot_uses_sd_sized_distance_guides_from_acceptance_cutoff() -> None:
    template_text = (Path(__file__).resolve().parents[1] / "templates" / "pool_detail.html").read_text(encoding="utf-8")

    assert "const HOME_ERROR_RATE_DISTANCE_STEP" not in template_text
    assert "const HOME_ERROR_RATE_GUIDE_MAX = 10" in template_text
    assert "const HOME_ERROR_RATE_VISIBLE_MAX = 0.25" in template_text
    assert "const errorMaxValue = isErrorRateMetric(metric)" not in template_text
    assert "const errorMaxSteps = isErrorRateMetric(metric)" not in template_text
    assert "HOME_ERROR_RATE_ACCEPTANCE_MAX + n * HOME_ERROR_RATE_DISTANCE_STEP" not in template_text
    assert "from cutoff" in template_text
    assert "HOME_ERROR_RATE_ACCEPTANCE_MAX + n * stats.sd" in template_text
    assert "HOME_ERROR_RATE_GUIDE_MAX - HOME_ERROR_RATE_ACCEPTANCE_MAX" in template_text
    assert "value < 0 || value > HOME_ERROR_RATE_GUIDE_MAX" in template_text
    assert "SD from cutoff" not in template_text
    assert ": [{ label: 'Mean', value: stats.mean, color: '#0072B2', dash: 'dash', step: 0 }]" in template_text
    assert "Math.abs(n * stats.sd).toFixed(2)" in template_text
    assert "const errorValues = (yValues || [])" in template_text
    assert "const meanY = errorValues.reduce((a, b) => a + b, 0) / errorValues.length" in template_text
    assert "const halfSpan = Math.max(spread * 0.75, Math.abs(meanY) * 0.4, 0.03)" in template_text
    assert "Math.max(0, meanY - halfSpan)" in template_text
    assert "Math.min(100, meanY + halfSpan)" in template_text
    assert "const color = '#4B5563'" in template_text

    assert "y1: HOME_ERROR_RATE_ACCEPTANCE_MAX" in template_text

    error_block_start = template_text.index("if (isErrorRateMetric(metric)) {\n              layout.shapes.push")
    error_block_end = template_text.index("return [...values, HOME_ERROR_RATE_ACCEPTANCE_MAX, 0, HOME_ERROR_RATE_GUIDE_MAX]", error_block_start)
    error_block = template_text[error_block_start:error_block_end]
    assert "fillcolor: '#009E73'" in error_block
    assert "fillcolor: '#CC79A7'" in error_block
    assert "line: { color: '#0f172a', width: 2.4, dash: 'solid' }" in error_block
    assert "layout.yaxis.range = [0, HOME_ERROR_RATE_VISIBLE_MAX]" in template_text
    assert "layout.yaxis.autorange = false" in template_text


def test_home_template_has_side_filter_for_trenda_plot() -> None:
    template_text = (Path(__file__).resolve().parents[1] / "templates" / "home.html").read_text(encoding="utf-8")

    assert 'id="home-side-filters"' in template_text
    assert '<span>Side</span>' in template_text
    assert 'value="A" checked' in template_text
    assert 'value="B" checked' in template_text
    assert "const sideFilters = document.getElementById('home-side-filters')" in template_text
    assert "function selectedSideTypes" in template_text
    assert "visibleSides.has(normalizeSide(row.side))" in template_text
    assert "Side: ${r.side || 'Unknown'}" in template_text


def test_home_template_removes_global_reagent_filter_for_trenda_plot() -> None:
    template_text = (Path(__file__).resolve().parents[1] / "templates" / "home.html").read_text(encoding="utf-8")

    assert 'id="home-reagent-filters"' not in template_text
    assert '<span>Reagent</span>' not in template_text
    assert "normalReagentFilterGroup" not in template_text
    assert "normalReagentFilterControl" not in template_text
    assert "reagentFilters" not in template_text
    assert "setFilterChecks(reagentFilters, true)" not in template_text
    assert "function normalizeReagent" in template_text
    assert "if (reagent.includes('1.5b')) return '1.5b';" in template_text
    assert "if (reagent.includes('sp300')) return 'sp300';" in template_text
    assert "if (reagent.includes('s1300')) return 's1300';" in template_text
    assert "function selectedReagentTypes() {\n            return new Set(Object.keys(reagentLabels));\n          }" in template_text
    assert "function selectedReagentLabel() {\n            return 'all reagents';\n          }" in template_text
    assert "visibleReagents.has(normalizeReagent(row.reagent_kit))" in template_text
    assert "Reagent: ${r.reagent_kit || 'Unknown'}" in template_text


def test_home_yield_g_uses_single_reagent_tab_threshold() -> None:
    template_text = (Path(__file__).resolve().parents[1] / "templates" / "home.html").read_text(encoding="utf-8")

    assert 'id="home-yield-g-kit-control" style="display:none;"' in template_text
    assert '<span>Yield G kit</span>' in template_text
    assert "Only applies to Yield G" in template_text
    assert 'id="home-yield-g-kit-tabs"' in template_text
    assert 'data-yield-g-reagent="1.5b"' in template_text
    assert 'data-yield-g-reagent="sp300"' in template_text
    assert 'data-yield-g-reagent="s1300"' in template_text
    assert "const HOME_YIELD_G_METRIC = 'Yield G'" in template_text
    assert "const HOME_YIELD_G_ACCEPTANCE_BY_REAGENT = { '1.5b': 500, sp300: 200, s1300: 500 }" in template_text
    assert "let activeYieldGReagent = '1.5b'" in template_text
    assert "function isYieldGMetric(metric)" in template_text
    assert "function yieldGAcceptanceMinForReagent(reagent)" in template_text
    assert "function yieldGPasses(value, reagent)" in template_text
    assert "function updateYieldGKitButtons" in template_text
    assert "function updateYieldGKitControlVisibility" in template_text
    assert "function updateReagentControlsForMetric" in template_text
    assert "const yieldGKitControl = document.getElementById('home-yield-g-kit-control')" in template_text
    assert "const yieldGKitTabs = document.getElementById('home-yield-g-kit-tabs')" in template_text
    assert "yieldGKitControl.style.display = show ? '' : 'none'" in template_text
    assert "function updateReagentControlsForMetric() {\n            updateYieldGKitControlVisibility();\n          }" in template_text
    assert "const acceptanceMin = yieldGAcceptanceMinForReagent(reagent)" in template_text
    assert "acceptanceMin !== null" in template_text
    assert "function applyStaticYieldGLayout(layout, values, reagent)" in template_text
    assert "text: `${reagentLabel} acceptance > ${acceptanceMin} Gb`" in template_text
    assert "line: { color: '#0072B2', width: 2.4, dash: 'dash' }" in template_text
    assert "const label = `${n > 0 ? '+' : '-'}${distance.toFixed(2)} from cutoff: ${val.toFixed(2)}`;" in template_text
    assert "fillcolor: '#CC79A7'" in template_text
    assert "fillcolor: '#009E73'" in template_text
    assert "title: { text: isYieldGMetric(metric) ? `${metric} (Gb)` : metric, standoff: 18 }" in template_text
    assert "metricDisplayValue(metric, metricValue(r, metric))" in template_text
    assert "if (isYieldGMetric(metric)) {\n              return selectedRows.filter((row) =>" in template_text
    assert "normalizeReagent(row.reagent_kit) === activeYieldGReagent" in template_text
    assert "if (isYieldGMetric(metric)) return yieldGPasses(v, activeYieldGReagent) ? '#009E73' : '#CC79A7'" in template_text
    assert "&& !isYieldGMetric(metric)" in template_text
    assert "layout.yaxis.range = [0, 1000]" in template_text
    assert "layout.yaxis.autorange = false" in template_text
    assert "activeYieldGReagent = normalizeReagent(button.dataset.yieldGReagent)" in template_text
    assert "updateReagentControlsForMetric();\n            updatePlotFromSelection();" in template_text
    assert "function plotCurrentSelection(poolSet) {\n            updateReagentControlsForMetric();" in template_text


def test_home_template_removes_compare_runs_heading() -> None:
    template_text = (Path(__file__).resolve().parents[1] / "templates" / "home.html").read_text(encoding="utf-8")

    assert "<h2>Compare runs</h2>" not in template_text


def test_mock_trenda_examples_use_real_reagents_and_mostly_standard_pool_ids() -> None:
    root = Path(__file__).resolve().parents[1]
    seed_script = (root / "scripts" / "seed_mock_pools.py").read_text(encoding="utf-8")
    run_plots = (root / "trenda" / "run_plots.html").read_text(encoding="utf-8")

    assert 'MOCK_REAGENT_KITS = ["1.5B 300c", "SP300", "S1300"]' in seed_script
    assert "NON_STANDARD_POOL_EVERY = 25" in seed_script
    assert "def _mock_pool_code" in seed_script

    assert "2B 300c" not in run_plots
    assert '"reagent_kit": "1.5B 300c"' in run_plots
    assert '"reagent_kit": "SP300"' in run_plots
    assert '"reagent_kit": "S1300"' in run_plots

    standard_pool_ids = set(re.findall(r'"pool_id": "(Pool_[0-9]{4})"', run_plots))
    non_standard_pool_ids = set(re.findall(r'"pool_id": "(Pool_MOCK[0-9]{6})"', run_plots))
    assert len(standard_pool_ids) > len(non_standard_pool_ids) * 10
    assert non_standard_pool_ids


def test_home_reset_button_restores_current_plot_context() -> None:
    template_text = (Path(__file__).resolve().parents[1] / "templates" / "home.html").read_text(encoding="utf-8")

    assert "const HOME_TRENDA_DEFAULT_MACHINE = 'LH00575'" in template_text
    assert "function resetHomeTrendPlot" in template_text
    assert "searchPool.value = ''" in template_text
    assert "pointSearch.value = ''" in template_text
    assert "setFilterChecks(pipelineFilters, true)" in template_text
    assert "setFilterChecks(sideFilters, true)" in template_text
    assert "setFilterChecks(reagentFilters, true)" not in template_text
    assert "rows.splice(0, rows.length, ...originalRows)" in template_text
    assert "resetZoomBtn.addEventListener('click', resetHomeTrendPlot)" in template_text
    assert "resetMetricSelect" not in template_text
    assert "activeMachine = machineGroups[HOME_TRENDA_DEFAULT_MACHINE]" not in template_text


def test_home_zoom_buttons_scale_x_and_y_ranges() -> None:
    template_text = (Path(__file__).resolve().parents[1] / "templates" / "home.html").read_text(encoding="utf-8")

    assert "function zoomNumericRange(range, factor, minSpan)" in template_text
    assert "const [newStart, newEnd] = zoomNumericRange(xRange, factor, HOME_TRENDA_MIN_ZOOM_X_SPAN_MS)" in template_text
    assert "const [newYStart, newYEnd] = zoomNumericRange(yRange, factor, getYZoomMinSpan(yRange))" in template_text
    assert "'yaxis.range': [newYStart, newYEnd]" in template_text
    assert "'yaxis.range': yRange" not in template_text


def test_aligned_limit_lines_are_solid() -> None:
    root = Path(__file__).resolve().parents[1]
    expected_home_line = "line: { color: '#0f172a', width: 2.4, dash: 'solid' }"
    expected_home_label = "font: { size: 11, color: '#0f172a' }"
    expected_pool_line = "line: { color: '#009E73', width: 2.4, dash: 'solid' }"

    home_template = (root / "templates" / "home.html").read_text(encoding="utf-8")
    pool_template = (root / "templates" / "pool_detail.html").read_text(encoding="utf-8")

    assert expected_home_line in home_template
    assert expected_home_label in home_template
    assert expected_pool_line in pool_template


def test_q30_background_bands_use_colour_blind_friendly_palette() -> None:
    root = Path(__file__).resolve().parents[1]
    home_expected_fragments = [
        "y1: acceptanceMin",
        "y0: acceptanceMin",
        "fillcolor: '#CC79A7'",
        "fillcolor: '#009E73'",
        "layout.yaxis.range = [Math.max(0, acceptanceMin - 5), 100]",
    ]
    pool_expected_fragments = [
        "y1: HOME_Q30_ACCEPTANCE_MIN",
        "y0: HOME_Q30_ACCEPTANCE_MIN",
        "fillcolor: '#CC79A7'",
        "fillcolor: '#009E73'",
        "layout.yaxis.range = [80, 100]",
    ]

    home_template = (root / "templates" / "home.html").read_text(encoding="utf-8")
    for fragment in home_expected_fragments:
        assert fragment in home_template

    pool_template = (root / "templates" / "pool_detail.html").read_text(encoding="utf-8")
    for fragment in pool_expected_fragments:
        assert fragment in pool_template


def test_q30_sd_guides_reach_full_percent_scale() -> None:
    root = Path(__file__).resolve().parents[1]
    home_template = (root / "templates" / "home.html").read_text(encoding="utf-8")
    pool_template = (root / "templates" / "pool_detail.html").read_text(encoding="utf-8")

    assert "const maxSteps = Math.max(maxBelow, maxAbove)" in home_template
    assert "const maxGuideSteps = isQ30Metric(metric)" in pool_template
    assert "Math.max(q30MaxBelow, q30MaxAbove)" in pool_template
    assert "HOME_Q30_ACCEPTANCE_MIN + n * stats.sd" in pool_template
    assert "label: '0%'" not in home_template
    assert "label: '100%'" not in home_template
    assert "label: '0%'" not in pool_template
    assert "label: '100%'" not in pool_template


def test_aligned_background_and_sd_colours_match_acceptance_range() -> None:
    root = Path(__file__).resolve().parents[1]
    home_template = (root / "templates" / "home.html").read_text(encoding="utf-8")
    pool_template = (root / "templates" / "pool_detail.html").read_text(encoding="utf-8")

    for template_text in (home_template, pool_template):
        assert "y1: HOME_ALIGNED_MIN" in template_text
        assert "y0: HOME_ALIGNED_MAX" in template_text
        assert "fillcolor: '#CC79A7'" in template_text
        assert "fillcolor: '#009E73'" in template_text
        assert "x: 1.1" in template_text
        assert "x: 1.04" not in template_text
        assert "x: 1.17" not in template_text

    assert "const maxBelow = Math.ceil((mean - 0) / sd)" in home_template
    assert "const maxAbove = Math.ceil((100 - mean) / sd)" in home_template
    assert "if (val < 0 || val > 100) continue" in home_template
    assert "const color = n === 0 ? '#0072B2' : '#4B5563'" in home_template
    assert "l.label === 'Observed mean' ? '%' : ''" in home_template
    assert "const alignedMaxBelow = isPercentAlignedMetric(metric)" in pool_template
    assert "Math.max(alignedMaxBelow, alignedMaxAbove)" in pool_template
    assert "if (isPercentAlignedMetric(metric) && (value < 0 || value > 100)) continue" in pool_template
    assert "const color = '#4B5563'" in pool_template
    assert "level.label === 'Observed mean'" in pool_template
    assert "`${formatMetricValue(level.value)}%`" in pool_template
