#!/usr/bin/env python3

import argparse
import csv
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pandas as pd

__version__ = "1.0.0"

TRANS_TABLE = str.maketrans("ATCG", "TAGC")
OUTPUT_COLS = ["Lane", "Sample_ID", "Index", "Index2"]


def parse_args() -> argparse.Namespace:
    """Get command-line arguments."""
    parser = argparse.ArgumentParser()
    parser.add_argument("-r", "--rundir", required=True, type=Path, help="Path to the Illumina run folder")
    parser.add_argument("-s", "--samplesheet", required=True, type=Path, help="Path to the samplesheet")
    parser.add_argument(
        "-c", "--checkindexes", action="store_true", help="Reverse complement indexes according to the RunInfo."
    )
    parser.add_argument(
        "--trim_adapters",
        action="store_true",
        help="Enable adapter trimming using --adapter_read1/--adapter_read2 (default: off).",
    )
    parser.add_argument(
        "--umi",
        action="store_true",
        help="Treat the 9 cycles after the first 10 index1 cycles as a UMI (I10U9). Default: non-UMI (I10N9).",
    )
    parser.add_argument("--adapter_read1", default="AGATCGGAAGAGCACACGTCTGAAC", help="Adapter sequence for Read 1.")
    parser.add_argument("--adapter_read2", default="AGATCGGAAGAGCGTCGTGTAGGGA", help="Adapter sequence for Read 2.")
    parser.add_argument("-v", "--version", action="version", version=f"%(prog)s: {__version__}")
    args = parser.parse_args()

    if not args.rundir.is_dir():
        parser.error(f"The directory {args.rundir} does not exist.")
    if not args.samplesheet.is_file():
        parser.error(f"The file {args.samplesheet} does not exist.")

    return args


def get_text(element: ET.Element, tag: str) -> str:
    """Extract stripped text from a child XML element, raising if missing or empty."""
    found = element.find(tag)
    if found is None or not found.text:
        raise ValueError(f"Tag '{tag}' not found or empty in XML.")
    return found.text.strip()


def parse_xml(path: Path) -> ET.Element:
    """Parse an XML file, raising a clear error if it is missing."""
    if not path.is_file():
        raise ValueError(f"{path.name} file not found in {path.parent}")
    return ET.parse(path).getroot()


def _parse_novaseq_x_plus(root: ET.Element, run_dir: Path) -> dict[str, Any]:
    """Parse NovaSeq X Plus specific parameters."""
    run_info: dict[str, Any] = {
        f"{el.get('ReadName', '')}Cycles": int(el.get("Cycles", "0")) for el in root.iterfind(".//PlannedReads/Read")
    }
    run_info.update(
        FlowCellType=get_text(root, "FlowCellType"),
        InstrumentType=get_text(root, "InstrumentType"),
        Instrument=get_text(root, "InstrumentSerialNumber"),
        Side=get_text(root, "Side"),
    )

    # Flowcell and reagent consumable details
    for el in root.iterfind("ConsumableInfo/ConsumableInfo"):
        el_type = el.findtext("Type")
        if el_type == "FlowCell":
            run_info["FlowCellType"] = get_text(el, "Mode")
            run_info["Flowcell"] = get_text(el, "SerialNumber")
            run_info["FlowCellLotNumber"] = get_text(el, "LotNumber")
        elif el_type == "Reagent":
            run_info["ReagentLotNumber"] = get_text(el, "LotNumber")

    # Index orientation from RunInfo.xml (index reads in run order: Index1, Index2)
    index_reads = [r for r in parse_xml(run_dir / "RunInfo.xml").iterfind(".//Read") if r.get("IsIndexedRead") == "Y"]
    for i, key in enumerate(("Index1Reverse", "Index2Reverse")):
        is_rc = i < len(index_reads) and index_reads[i].get("IsReverseComplement") == "Y"
        run_info[key] = "Y" if is_rc else "N"

    return run_info


def _parse_legacy_novaseq(root: ET.Element) -> dict[str, Any]:
    """Parse legacy NovaSeq 6000 specific parameters."""
    return {
        "Read1Cycles": int(get_text(root, ".//Read1NumberOfCycles")),
        "Read2Cycles": int(get_text(root, ".//Read2NumberOfCycles")),
        "Index1Cycles": int(get_text(root, ".//IndexRead1NumberOfCycles")),
        "Index2Cycles": int(get_text(root, ".//IndexRead2NumberOfCycles")),
        "Flowcell": get_text(root, ".//FlowCellSerialBarcode"),
        "FlowCellType": "UNKNOWN",
        "InstrumentType": "UNKNOWN",
        "Instrument": "UNKNOWN",
        "Side": "UNKNOWN",
        "Index1Reverse": "N",
        "Index2Reverse": "Y",
    }


def parse_run_info(run_dir: Path) -> dict[str, Any]:
    """Parse RunParameters.xml (and RunInfo.xml for NovaSeq X Plus) to extract run information."""
    root = parse_xml(run_dir / "RunParameters.xml")
    if root.find(".//PlannedReads") is not None:
        run_info = _parse_novaseq_x_plus(root, run_dir)
    else:
        run_info = _parse_legacy_novaseq(root)
    run_info["RunID"] = get_text(root, "RunId")
    return run_info


def read_samplesheet(file_path: Path) -> pd.DataFrame:
    """Read samplesheet from either xlsx or csv file."""
    if file_path.suffix == ".xlsx":
        try:
            return pd.read_excel(file_path)
        except ImportError:
            sys.exit("Error: 'openpyxl' is required to read Excel files. Please install it.")
    return pd.read_csv(file_path)


def reverse_complement(seqs: pd.Series) -> pd.Series:
    """Return the reverse complement of each DNA sequence in a Series."""
    return seqs.str.translate(TRANS_TABLE).str[::-1]


def process_samplesheet(df: pd.DataFrame, run_info: dict[str, Any], check_indexes: bool) -> pd.DataFrame:
    """Normalize sample ID and index columns, optionally reverse complementing indexes."""
    df = df.rename(columns={"Content_Desc": "Sample_ID"})

    # Indexes are either in separate Index and Index2 columns or combined as '<Index>-<Index2>' in Index
    if "Index2" not in df:
        split_df = df["Index"].astype(str).str.split("-", n=1, expand=True)
        df["Index"] = split_df[0]
        df["Index2"] = split_df[1] if split_df.shape[1] > 1 else ""

    df[["Index", "Index2"]] = df[["Index", "Index2"]].fillna("")

    if check_indexes:
        for col, key in (("Index", "Index1Reverse"), ("Index2", "Index2Reverse")):
            if run_info[key] == "Y":
                df[col] = reverse_complement(df[col])

    return df


def generate_cycle_string(run_info: dict[str, Any], umi: bool = False) -> str:
    """Generate the OverrideCycles string for BCLConvert.

    Index1 is I10 followed by 9 cycles that are either read as a UMI (U9) or skipped (N9).
    """
    index1, index2 = run_info["Index1Cycles"], run_info["Index2Cycles"]
    if index1 < 19:
        sys.exit(f"Number of cycles needs to be >=19, but is {index1}")

    index1_str = f"I10{'U' if umi else 'N'}9" + (f"N{index1 - 19}" if index1 > 19 else "")
    index2_str = "I10" + (f"N{index2 - 10}" if index2 > 10 else "")
    return ";".join([f"Y{run_info['Read1Cycles']}", index1_str, index2_str, f"Y{run_info['Read2Cycles']}"])


def prepare_demux_sheet(df: pd.DataFrame) -> pd.DataFrame:
    """Expand comma-separated lanes into one row per lane and select/sort output columns."""
    df = df.assign(Lane=df["Lane"].astype(str).str.split(",")).explode("Lane")
    df["Lane"] = df["Lane"].astype(int)
    return df[OUTPUT_COLS].sort_values(by=OUTPUT_COLS)


def write_demux_sheet(
    df: pd.DataFrame,
    run_info: dict[str, Any],
    cycle_str: str,
    adapter1: str,
    adapter2: str,
    trim_adapters: bool = False,
) -> None:
    """Write the BCLConvert demux samplesheet."""
    settings = ["[BCLConvert_Settings]"]
    if trim_adapters:
        settings += ["AdapterBehavior,trim", f"AdapterRead1,{adapter1}", f"AdapterRead2,{adapter2}"]
    settings.append(f"OverrideCycles,{cycle_str}")

    with open(f"{run_info['RunID']}.demux_samplesheet.csv", "w") as outfile:
        outfile.write("[Header]\nFileFormatVersion,2\n\n")
        outfile.write("\n".join(settings) + "\n\n")
        outfile.write("[BCLConvert_Data]\n")
        df.to_csv(outfile, index=False)


def write_run_info(run_info: dict[str, Any]) -> None:
    """Write the runinfo dict to a CSV file with sorted keys for deterministic output."""
    keys = sorted(run_info)
    with open(f"{run_info['Flowcell']}.runinfo.csv", "w", newline="") as cfile:
        writer = csv.writer(cfile)
        writer.writerow(keys)
        writer.writerow(run_info[key] for key in keys)


def main() -> None:
    """Main entry point for the script."""
    args = parse_args()
    run_info = parse_run_info(args.rundir)

    df = process_samplesheet(read_samplesheet(args.samplesheet), run_info, args.checkindexes)
    cycle_str = generate_cycle_string(run_info, args.umi)

    write_demux_sheet(
        prepare_demux_sheet(df), run_info, cycle_str, args.adapter_read1, args.adapter_read2, args.trim_adapters
    )
    write_run_info(run_info)


if __name__ == "__main__":
    main()
