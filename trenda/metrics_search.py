import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime
import pandas as pd
from interop import summary, read
from interop import py_interop_run_metrics

SAMPLESHEETS_DIR = "/data/samplesheets"
ALLOWED_MACHINE = "LH00575"


def _samplesheets_root() -> str:
    """
    Return the samplesheet directory used by the TrendA filter.

    Teaching note:
    - MarsGenLab already standardizes samplesheets at /data/samplesheets inside
      Docker. Reading the same env vars here prevents TrendA from depending on
      the old absolute scratch path.
    """
    return (
        os.getenv("TRENDA_SAMPLESHEETS_ROOT")
        or os.getenv("SAMPLESHEETS_ROOT")
        or SAMPLESHEETS_DIR
    )


def _parse_run_date(date_text: str) -> str:
    """
    Parse RunInfo.xml <Date> in multiple possible formats and normalize to YYYY-MM-DD.
    """
    s = (date_text or "").strip()

    for fmt in (
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S",
        "%m/%d/%Y %I:%M:%S %p",
        "%m/%d/%Y %H:%M:%S",
    ):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass

    # Fallback: looks like YYYY-MM-DD
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]

    return "Unparsed"


def _infer_machine(run_name: str) -> str:
    """
    Infer sequencer machine ID from the directory/run name.
    Example run name formats include:
      20250919_LH00575_0086_A22F7HNLT1
      2025...._A00420_....
    """
    s = (run_name or "")
    if "LH00575" in s:
        return "LH00575"
    if "A00420" in s:
        return "A00420"
    return "Unknown"


def _strip_ns(tag: str) -> str:
    """Convert '{namespace}Tag' -> 'Tag'."""
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _parse_runparameters(runparameters_path: str):
    """
    Returns (side, reagent_kit_name, experiment_name) from RunParameters.xml.

    - side: text from <Side>
    - reagent_kit_name: <Name> where sibling <Type> == 'Reagent'
    - experiment_name: text from <ExperimentName> (your pool_id)
    """
    side = "N/A"
    reagent_kit = "N/A"
    experiment_name = "N/A"

    try:
        tree = ET.parse(runparameters_path)
        root = tree.getroot()

        # Side + ExperimentName (namespace-agnostic)
        for elem in root.iter():
            tag = _strip_ns(elem.tag)
            if tag == "Side" and (elem.text and elem.text.strip()):
                side = elem.text.strip()
            elif tag == "ExperimentName" and (elem.text and elem.text.strip()):
                experiment_name = elem.text.strip()

        # Reagent kit: find a ConsumableInfo with Type == Reagent and take Name
        for ci in root.iter():
            if _strip_ns(ci.tag) != "ConsumableInfo":
                continue

            ci_type = None
            ci_name = None
            for child in list(ci):
                ctag = _strip_ns(child.tag)
                if ctag == "Type" and child.text:
                    ci_type = child.text.strip()
                elif ctag == "Name" and child.text:
                    ci_name = child.text.strip()

            if ci_type == "Reagent" and ci_name:
                reagent_kit = ci_name
                break  # take first reagent entry

    except FileNotFoundError:
        return "File Not Found", "File Not Found", "File Not Found"
    except Exception as e:
        return f"Error: {e}", f"Error: {e}", f"Error: {e}"

    return side, reagent_kit, experiment_name


def _samplesheet_contains_keywords(pool_id: str, samplesheets_dir: str = SAMPLESHEETS_DIR):
    """
    Opens LOCAL samplesheet and scans full text for RMH or HAEM keywords.

    RSYNC REMOVED:
    - If samplesheet is missing locally, returns False with reason MissingLocalSamplesheet.
    """
    pool_id = (pool_id or "").strip()
    samplesheet_path = os.path.join(samplesheets_dir, f"{pool_id}.hpc.csv")

    if not os.path.exists(samplesheet_path):
        return False, samplesheet_path, "MissingLocalSamplesheet"

    rx_rmh = re.compile(r"rmh", re.IGNORECASE)
    rx_haem = re.compile(r"haem", re.IGNORECASE)

    try:
        with open(samplesheet_path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()

        hit_rmh = bool(rx_rmh.search(text))
        hit_haem = bool(rx_haem.search(text))

        if hit_rmh or hit_haem:
            matched = []
            if hit_rmh:
                matched.append("RMH")
            if hit_haem:
                matched.append("HAEM")
            return True, samplesheet_path, ",".join(matched) + " (Local)"

        return False, samplesheet_path, "NoKeywordMatch"

    except Exception as e:
        return False, samplesheet_path, f"ReadError:{e}"


def process_run_metrics(input_csv, output_csv):
    """
    Processes sequencing run metrics and saves them to a summary CSV file.

    Now:
    - Only includes runs from LH00575.
    - Filters runs by LOCAL samplesheet keywords (RMH/HAEM).
    - Extracts Side and Reagent Kit from RunParameters.xml.
    """
    if not os.path.exists(input_csv):
        print(f"⚠️ Input file not found: {input_csv}. Writing empty output.")
        pd.DataFrame().to_csv(output_csv, index=False)
        return

    df = pd.read_csv(input_csv)
    required_cols = {"Full Path", "Directory Name"}
    missing_cols = [c for c in required_cols if c not in df.columns]
    if missing_cols:
        print(f"⚠️ Missing required column(s) {missing_cols} in {input_csv}. Writing empty output.")
        pd.DataFrame().to_csv(output_csv, index=False)
        return

    pairs = (
        df[["Full Path", "Directory Name"]]
        .dropna(subset=["Full Path", "Directory Name"])
        .astype(str)
        .values
        .tolist()
    )

    if not pairs:
        print(f"⚠️ No valid runs found in {input_csv}. Writing empty output.")
        pd.DataFrame().to_csv(output_csv, index=False)
        return

    all_summaries = []

    for directory, run_name in pairs:
        try:
            # --- Determine machine and skip non-LH00575 ---
            machine = _infer_machine(run_name)
            if machine != ALLOWED_MACHINE:
                print(
                    f"⏭️ Skipping {run_name} | Machine={machine} "
                    f"(only {ALLOWED_MACHINE} is processed now)."
                )
                continue

            # --- Read run metrics ---
            if not os.path.isdir(directory):
                print(f"⚠️ Missing run directory: {directory} (Run Name: {run_name})")
                continue

            run_metrics = read(directory)
            total_summary = summary(run_metrics, level="Total")
            total_summary_df = pd.DataFrame(total_summary)

            # --- Run date from RunInfo.xml ---
            run_info_path = os.path.join(directory, "RunInfo.xml")
            date = "N/A"
            try:
                tree = ET.parse(run_info_path)
                root = tree.getroot()

                date_elem = root.find(".//Date")
                if date_elem is not None and date_elem.text:
                    date = _parse_run_date(date_elem.text)
                else:
                    date = "Date Not Found"
            except FileNotFoundError:
                date = "File Not Found"
            except Exception as e:
                date = f"Error: {e}"

            # --- Side / Reagent Kit / Pool ID (ExperimentName) from RunParameters.xml ---
            runparameters_path = os.path.join(directory, "RunParameters.xml")
            side, reagent_kit, pool_id = _parse_runparameters(runparameters_path)

            # --- Filter by LOCAL samplesheet content ---
            passes, ss_path, matched = _samplesheet_contains_keywords(pool_id, _samplesheets_root())
            if not passes:
                print(
                    f"⏭️ Skipping {run_name} | Machine={machine} | "
                    f"Pool ID={pool_id} | Reason={matched} | Samplesheet={ss_path}"
                )
                continue

            # --- Add metadata columns FIRST ---
            total_summary_df.insert(0, "Machine", machine or "No data")
            total_summary_df.insert(1, "Run Name", run_name or "No data")
            total_summary_df.insert(2, "Date", date if date else "No data")
            total_summary_df.insert(3, "Pool ID", pool_id if pool_id else "No data")
            total_summary_df.insert(4, "Side", side if side else "No data")
            total_summary_df.insert(5, "Reagent Kit", reagent_kit if reagent_kit else "No data")
            total_summary_df.insert(6, "Samplesheet Match", matched if matched else "No data")
            total_summary_df.insert(7, "Samplesheet", ss_path if ss_path else "No data")

            all_summaries.append(total_summary_df)

        except Exception as e:
            print(f"⚠️ Error processing {directory}: {e}")
            continue

    if all_summaries:
        final_summary_df = pd.concat(all_summaries, ignore_index=True)
        final_summary_df.to_csv(output_csv, index=False)
        print(f"2️⃣ ✅ Summary saved to {output_csv}")
    else:
        pd.DataFrame().to_csv(output_csv, index=False)
        print(f"2️⃣ ⚠️ No valid summaries were generated. Wrote empty output: {output_csv}")
