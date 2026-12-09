#!/usr/bin/env python3

import argparse
import logging
import os
import re
import sys

import pandas as pd

logger = logging.getLogger(__name__)

SAMPLESHEET_COLUMNS = {
    "lanes": "Lanes",
    "sample_id": "Sample ID",
    "index1": "Index 1",
    "index2": "Index 2",
    "project": "Project",
}

# Normalized samplesheet consumed by the DEMULTIPLEX subworkflow and prepare_dragen_demux.py
DEMUX_COLUMNS = ["Flowcell ID", "Lane", "Sample_ID", "Index", "Index2", "Project", "Exceptions"]

QC_FILTER_COLUMN = "RUN ID"
QC_REQUIRED_COLUMNS = ["ACCESSION NUMBER", "RUN ID", "SAMPLE ID"]


class SamplesheetError(Exception):
    """Raised when an input sheet cannot be classified or parsed."""


def parse_args() -> argparse.Namespace:
    """Parse command line arguments.

    Returns:
        Parsed command line arguments.
    """
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-i", "--inputs", nargs="*", default=[], help="CLE run samplesheets.")
    parser.add_argument("-q", "--qc_metrics", nargs="*", default=[], help="QC metrics sheets.")
    parser.add_argument("-a", "--assay", default="cGS", help="Assay name to keep, matched ignoring case.")
    parser.add_argument("-p", "--prefix", required=True, help="Prefix for output files.")
    parser.add_argument("-o", "--outdir", default=".", help="Directory to save output files.")

    args = parser.parse_args()
    if not args.inputs and not args.qc_metrics:
        parser.error("Provide at least one of --inputs or --qc_metrics.")

    return args


def normalize_column(name: object) -> str:
    """Strip whitespace and the required-field marker '*' from a column name.

    Args:
        name: Column name.

    Returns:
        Normalized column name.
    """
    return str(name).strip().rstrip("*").strip()


def read_sheet(path: str) -> pd.DataFrame:
    """Read a CSV, TSV, or Excel sheet as text with normalized column names and stripped values.

    Args:
        path: Sheet to read.

    Returns:
        DataFrame of strings, with empty cells as ''.

    Raises:
        SamplesheetError: If the file type is not supported.
    """
    lower = path.lower()
    if lower.endswith(".xlsx"):
        df = pd.read_excel(path, dtype=str, engine="openpyxl")
    elif lower.endswith((".csv", ".tsv")):
        df = pd.read_csv(path, dtype=str, sep="\t" if lower.endswith(".tsv") else ",", encoding="utf-8-sig")
    else:
        raise SamplesheetError(f"Input '{path}' does not end in '.xlsx', '.csv', or '.tsv'.")

    df.columns = [normalize_column(c) for c in df.columns]
    df = df.fillna("").apply(lambda col: col.str.strip())

    # Drop fully empty rows, e.g. trailing rows in Excel sheets
    return df[df.ne("").any(axis=1)].reset_index(drop=True)


def classify_sheet(df: pd.DataFrame, path: str) -> str:
    """Determine whether a sheet is a run samplesheet or a QC metrics sheet.

    Args:
        df: Sheet read by read_sheet.
        path: Path of the sheet, for error messages.

    Returns:
        'samplesheet' or 'qc_metrics'.

    Raises:
        SamplesheetError: If the sheet matches neither format.
    """
    columns = set(df.columns)
    # The project column is named 'Sample_Project' in some sheets
    if {"Sample ID", "Index 1", "Index 2"} <= columns and columns & {"Project", "Sample_Project"}:
        return "samplesheet"
    if set(QC_REQUIRED_COLUMNS) <= columns:
        return "qc_metrics"

    raise SamplesheetError(
        f"Input '{path}' is neither a run samplesheet (Lanes, Sample ID, Index 1, Index 2, Project) "
        f"nor a QC metrics sheet ({', '.join(QC_REQUIRED_COLUMNS)}). Found columns: {', '.join(df.columns)}."
    )


def flowcell_from_filename(path: str) -> str:
    """Get the flowcell from a run samplesheet named <flowcell>_<date>_CLE_<run>.csv.

    Args:
        path: Path of the run samplesheet.

    Returns:
        Flowcell ID.

    Raises:
        SamplesheetError: If the filename does not start with a flowcell.
    """
    name = os.path.basename(path)
    flowcell = name.split("_", 1)[0]
    if "_" not in name or not re.fullmatch(r"[A-Za-z0-9]+", flowcell):
        raise SamplesheetError(f"Cannot get the flowcell from '{name}'. Expected '<flowcell>_<date>_CLE_<run>.csv'.")

    return flowcell


def contains_assay(values: pd.Series, assay: str) -> pd.Series:
    """Check which values contain the assay name, ignoring case.

    Args:
        values: Values to check.
        assay: Assay name.

    Returns:
        Boolean Series.
    """
    return values.str.contains(assay, case=False, regex=False)


def parse_samplesheet(df: pd.DataFrame, path: str, assay: str) -> pd.DataFrame:
    """Keep the assay rows of a run samplesheet, in the normalized demultiplex format.

    Args:
        df: Sheet read by read_sheet.
        path: Path of the sheet, used to get the flowcell.
        assay: Assay name to keep.

    Returns:
        DataFrame with DEMUX_COLUMNS.

    Raises:
        SamplesheetError: If required values are missing or a sample is listed more than once.
    """
    df = df.rename(columns={"Sample_Project": "Project"})
    missing = [c for c in SAMPLESHEET_COLUMNS.values() if c not in df.columns]
    if missing:
        raise SamplesheetError(f"Samplesheet '{path}' is missing columns: {', '.join(missing)}.")

    df = df[contains_assay(df["Project"], assay)]
    if df.empty:
        logger.warning("Samplesheet '%s' has no rows with Project containing '%s'.", path, assay)
        return pd.DataFrame(columns=DEMUX_COLUMNS)

    empty = df[df[["Lanes", "Sample ID", "Index 1"]].eq("").any(axis=1)]
    if not empty.empty:
        raise SamplesheetError(
            f"Samplesheet '{path}' has rows missing Lanes, Sample ID, or Index 1: {', '.join(empty['Sample ID'])}."
        )

    duplicates = df.loc[df["Sample ID"].duplicated(), "Sample ID"].unique()
    if len(duplicates):
        raise SamplesheetError(f"Samplesheet '{path}' lists samples more than once: {', '.join(duplicates)}.")

    lanes = df["Lanes"].str.replace(r"\s+", "", regex=True)
    if not lanes.str.fullmatch(r"\d+(,\d+)*").all():
        raise SamplesheetError(f"Samplesheet '{path}' has Lanes that are not comma-separated numbers.")

    return pd.DataFrame(
        {
            "Flowcell ID": flowcell_from_filename(path),
            "Lane": lanes,
            "Sample_ID": df["Sample ID"],
            "Index": df["Index 1"].str.upper(),
            "Index2": df["Index 2"].str.upper(),
            "Project": df["Project"],
            "Exceptions": df.get("Exceptions", ""),
        }
    )[DEMUX_COLUMNS]


def parse_qc_metrics(df: pd.DataFrame, path: str, assay: str) -> pd.DataFrame:
    """Keep the assay rows of a QC metrics sheet.

    Args:
        df: Sheet read by read_sheet.
        path: Path of the sheet, for log messages.
        assay: Assay name to keep.

    Returns:
        QC metrics rows whose RUN ID contains the assay name.
    """
    df = df[contains_assay(df[QC_FILTER_COLUMN], assay)]
    if df.empty:
        logger.warning("QC metrics '%s' has no rows with %s containing '%s'.", path, QC_FILTER_COLUMN, assay)

    return df


def main() -> None:
    """Split and filter the input sheets."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    args = parse_args()

    samplesheets = []
    qc_metrics = []
    try:
        for path, expected in [(p, "samplesheet") for p in args.inputs] + [(p, "qc_metrics") for p in args.qc_metrics]:
            df = read_sheet(path)
            kind = classify_sheet(df, path)
            if kind != expected:
                option = "--qc_metrics" if kind == "qc_metrics" else "--input"
                raise SamplesheetError(
                    f"Input '{path}' is a {kind.replace('_', ' ')} sheet. Provide it with '{option}'."
                )
            if kind == "samplesheet":
                samplesheets.append(parse_samplesheet(df, path, args.assay))
            else:
                qc_metrics.append(parse_qc_metrics(df, path, args.assay))
            logger.info("Read '%s' as %s.", path, kind)

        demux = pd.concat(samplesheets, ignore_index=True) if samplesheets else pd.DataFrame(columns=DEMUX_COLUMNS)
        duplicates = demux.loc[demux.duplicated(["Flowcell ID", "Sample_ID"]), "Sample_ID"].unique()
        if len(duplicates):
            raise SamplesheetError(f"Samples are listed more than once for the same flowcell: {', '.join(duplicates)}.")
    except (SamplesheetError, ValueError, OSError) as error:
        logger.error(error)
        sys.exit(1)

    os.makedirs(args.outdir, exist_ok=True)
    if samplesheets:
        out = os.path.join(args.outdir, f"{args.prefix}.samplesheet.csv")
        demux.to_csv(out, index=False)
        logger.info("Wrote %d %s samples to '%s'.", len(demux), args.assay, out)

    if qc_metrics:
        qc = pd.concat(qc_metrics, ignore_index=True)
        out = os.path.join(args.outdir, f"{args.prefix}.qc_metrics.csv")
        qc.to_csv(out, index=False)
        logger.info("Wrote %d %s QC metrics rows to '%s'.", len(qc), args.assay, out)


if __name__ == "__main__":
    main()
