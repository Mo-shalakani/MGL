from __future__ import annotations

from app.services.run_parameters import parse_reagent_kit_from_run_parameters


def test_parse_reagent_kit_from_run_parameters(tmp_path) -> None:
    run_parameters = tmp_path / "RunParameters.xml"
    run_parameters.write_text(
        """
        <RunParameters>
          <ConsumableInfo>
            <Type>FlowCell</Type>
            <Name>ABC123</Name>
          </ConsumableInfo>
          <ConsumableInfo>
            <Type>Reagent</Type>
            <Name>SP300</Name>
          </ConsumableInfo>
        </RunParameters>
        """,
        encoding="utf-8",
    )

    assert parse_reagent_kit_from_run_parameters(run_parameters) == "SP300"


def test_parse_reagent_kit_from_namespaced_run_parameters(tmp_path) -> None:
    run_parameters = tmp_path / "RunParameters.xml"
    run_parameters.write_text(
        """
        <rp:RunParameters xmlns:rp="urn:illumina">
          <rp:ConsumableInfo>
            <rp:Type>Reagent</rp:Type>
            <rp:Name>1.5B 300c</rp:Name>
          </rp:ConsumableInfo>
        </rp:RunParameters>
        """,
        encoding="utf-8",
    )

    assert parse_reagent_kit_from_run_parameters(run_parameters) == "1.5B 300c"
