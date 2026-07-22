from __future__ import annotations

from decimal import Decimal

from trenda.mgl_database import build_trenda_dataframe


def test_build_trenda_dataframe_maps_mgl_interop_rows() -> None:
    df = build_trenda_dataframe(
        [
            {
                "pool_code": "Pool_4022",
                "run_name": "20260612_LH00575_0263_A22K7JCLT1",
                "target_beds": "Haemoncv3, RMH200Solidv3",
                "vpanels": "Haemoncv3, RMH200Solidv3",
                "cluster_count_pf": Decimal("2329958055"),
                "reads": Decimal("200"),
                "reads_pf": Decimal("150"),
                "percent_gt_q30": Decimal("93.48"),
                "extras": {},
            }
        ]
    )

    row = df.iloc[0].to_dict()
    assert row["Machine"] == "LH00575"
    assert row["Run Name"] == "20260612_LH00575_0263_A22K7JCLT1"
    assert row["Date"] == "2026-06-12"
    assert row["Pool ID"] == "Pool_4022"
    assert row["Side"] == "A"
    assert row["Reagent Kit"] == "No data"
    assert row["Samplesheet Match"] == "RMH,HAEM (MGL DB)"
    assert row["Cluster Count Pf"] == 2329958055.0
    assert row["% Read Pf"] == 75.0
    assert row["% >= Q30"] == 93.48


def test_build_trenda_dataframe_prefers_interop_extras_when_present() -> None:
    df = build_trenda_dataframe(
        [
            {
                "pool_code": "Pool_4017",
                "interop_run_folder": "20260604_LH00575_0258_B22JNGGLT1",
                "pipeline": "Germline",
                "target_beds": "GaleasHereditary",
                "extras": {"side": "B", "reagent_kit": "SP300"},
            }
        ]
    )

    row = df.iloc[0].to_dict()
    assert row["Pipeline"] == "Germline"
    assert row["Side"] == "B"
    assert row["Reagent Kit"] == "SP300"
    assert row["Samplesheet Match"] == "GaleasHereditary (MGL DB)"


def test_build_trenda_dataframe_prefers_reagent_column_over_extras() -> None:
    df = build_trenda_dataframe(
        [
            {
                "pool_code": "Pool_4018",
                "run_name": "20260605_LH00575_0259_A22JNKLT1",
                "reagent_kit": "S1300",
                "extras": {"reagent_kit": "SP300"},
            }
        ]
    )

    row = df.iloc[0].to_dict()
    assert row["Reagent Kit"] == "S1300"


def test_build_trenda_dataframe_can_filter_by_machine() -> None:
    df = build_trenda_dataframe(
        [
            {
                "pool_code": "Pool_A",
                "run_name": "20260612_LH00575_0263_A22K7JCLT1",
            },
            {
                "pool_code": "Pool_B",
                "run_name": "260220_A00420_1457_VAL38CFDNA",
            },
        ],
        machine_filter="LH00575",
    )

    assert list(df["Pool ID"]) == ["Pool_A"]
