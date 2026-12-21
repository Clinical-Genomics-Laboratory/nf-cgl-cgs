#!/usr/bin/env python3

import argparse
import csv
import logging
import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor

logger = logging.getLogger(__name__)

REQUIRED_COLUMNS = ["RGID", "RGSM", "RGLB", "Lane", "Read1File", "Read2File"]
READ_COLUMNS = ["Read1File", "Read2File"]
DEFAULT_FASTQ_LIST = "Analysis/1/Data/cGS/BCLConvert/fastq/Reports/fastq_list.csv"
DEFAULT_FASTQ_DIR = "Analysis/1/Data/cGS/BCLConvert/fastq/cGS"


class StageError(Exception):
    """Raised when the on-board fastq list does not match the samplesheet."""


def parse_args() -> argparse.Namespace:
    """Parse command line arguments.

    Returns:
        Parsed command line arguments.
    """
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-r", "--rundir", required=True, help="Illumina run directory.")
    parser.add_argument("-s", "--samplesheet", required=True, help="Normalized samplesheet for one flowcell.")
    parser.add_argument(
        "-f",
        "--onboard_fastq_list",
        default=DEFAULT_FASTQ_LIST,
        help="On-board fastq list, relative to the run directory or absolute. Default: %(default)s.",
    )
    parser.add_argument(
        "-d",
        "--onboard_fastq_dir",
        default=DEFAULT_FASTQ_DIR,
        help="Directory of the on-board FastQ files, relative to the run directory or absolute. Default: %(default)s.",
    )
    parser.add_argument("-o", "--outdir", required=True, help="Directory to copy the FastQ files to.")
    parser.add_argument("-l", "--fastq_list", default="fastq_list.scratch.csv", help="Output fastq list.")
    parser.add_argument("-t", "--threads", type=int, default=1, help="Number of files to copy at once.")

    return parser.parse_args()


def read_sample_ids(samplesheet: str) -> list[str]:
    """Read the sample IDs from a normalized samplesheet.

    Args:
        samplesheet: Normalized samplesheet with a Sample_ID column.

    Returns:
        Sample IDs in samplesheet order.
    """
    with open(samplesheet, newline="", encoding="utf-8-sig") as file:
        return list(dict.fromkeys(row["Sample_ID"].strip() for row in csv.DictReader(file) if row["Sample_ID"].strip()))


def read_fastq_list(path: str) -> tuple[list[str], list[dict[str, str]]]:
    """Read an on-board fastq list.

    Args:
        path: Path to the fastq list.

    Returns:
        Column names and rows.

    Raises:
        StageError: If the fastq list is missing or lacks required columns.
    """
    if not os.path.isfile(path):
        raise StageError(f"On-board fastq list '{path}' does not exist. Has on-board analysis finished?")

    with open(path, newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        columns = [c.strip() for c in reader.fieldnames or []]
        reader.fieldnames = columns
        missing = [c for c in REQUIRED_COLUMNS if c not in columns]
        if missing:
            raise StageError(f"On-board fastq list '{path}' is missing columns: {', '.join(missing)}.")

        return columns, [{c: (v or "").strip() for c, v in row.items() if c is not None} for row in reader]


def index_fastqs(fastq_dir: str) -> dict[str, list[str]]:
    """Find FastQ files under the FastQ directory by file name.

    Args:
        fastq_dir: Directory to search recursively.

    Returns:
        Paths by file name.
    """
    fastqs: dict[str, list[str]] = {}
    for root, _, files in os.walk(fastq_dir, followlinks=True):
        for name in files:
            if name.endswith((".fastq.gz", ".fastq", ".fq.gz", ".fastq.ora")):
                fastqs.setdefault(name, []).append(os.path.join(root, name))
    return fastqs


def resolve_fastq(path: str, fastq_list_dir: str, fastq_dir: str, fastq_index: dict[str, list[str]]) -> str:
    """Find a FastQ file listed in the on-board fastq list.

    Args:
        path: Path from the fastq list.
        fastq_list_dir: Directory of the fastq list, for relative paths.
        fastq_dir: FastQ directory, for relative paths and paths written on the instrument.
        fastq_index: FastQ paths by file name, built on first use.

    Returns:
        Path to the FastQ file.

    Raises:
        StageError: If the FastQ file cannot be found, or its name matches more than one file.
    """
    candidates = [path] if os.path.isabs(path) else [os.path.join(fastq_list_dir, path), os.path.join(fastq_dir, path)]
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate

    if not fastq_index:
        fastq_index.update(index_fastqs(fastq_dir))
    matches = fastq_index.get(os.path.basename(path), [])
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise StageError(f"FastQ '{path}' matches more than one file under '{fastq_dir}': {', '.join(matches)}.")

    raise StageError(f"FastQ '{path}' from the on-board fastq list was not found under '{fastq_dir}'.")


def select_rows(
    rows: list[dict[str, str]], sample_ids: list[str], fastq_list_dir: str, fastq_dir: str
) -> list[tuple[dict[str, str], dict[str, str]]]:
    """Keep the fastq list rows of the samplesheet samples and find their FastQ files.

    Args:
        rows: On-board fastq list rows.
        sample_ids: Samples to keep.
        fastq_list_dir: Directory of the fastq list.
        fastq_dir: FastQ directory.

    Returns:
        Each kept row with its source FastQ path by read column.

    Raises:
        StageError: If a sample has no rows, or a FastQ file cannot be found or is listed twice.
    """
    wanted = set(sample_ids)
    fastq_index: dict[str, list[str]] = {}
    selected = []
    for row in rows:
        if row["RGSM"] not in wanted:
            continue
        sources = {c: resolve_fastq(row[c], fastq_list_dir, fastq_dir, fastq_index) for c in READ_COLUMNS}
        selected.append((row, sources))

    missing = [s for s in sample_ids if s not in {row["RGSM"] for row, _ in selected}]
    if missing:
        raise StageError(f"No rows in the on-board fastq list for samples: {', '.join(missing)}.")

    names = [os.path.basename(src) for _, sources in selected for src in sources.values()]
    duplicates = sorted({n for n in names if names.count(n) > 1})
    if duplicates:
        raise StageError(f"FastQ file names are listed more than once: {', '.join(duplicates)}.")

    return selected


def copy_fastqs(
    selected: list[tuple[dict[str, str], dict[str, str]]], outdir: str, threads: int
) -> list[dict[str, str]]:
    """Copy FastQ files to the output directory.

    Args:
        selected: Rows with their source FastQ paths.
        outdir: Directory to copy the FastQ files to.
        threads: Number of files to copy at once.

    Returns:
        Rows with Read1File and Read2File set to the absolute paths of the copies.
    """
    os.makedirs(outdir, exist_ok=True)
    outdir = os.path.abspath(outdir)

    copies = {src: os.path.join(outdir, os.path.basename(src)) for _, sources in selected for src in sources.values()}

    def copy(item: tuple[str, str]) -> None:
        src, dest = item
        logger.info("Copying '%s' to '%s'.", src, dest)
        shutil.copyfile(src, dest)

    with ThreadPoolExecutor(max_workers=max(1, threads)) as pool:
        list(pool.map(copy, copies.items()))

    return [{**row, **{c: copies[src] for c, src in sources.items()}} for row, sources in selected]


def copy_reports(fastq_list: str, rundir: str, reports_dir: str) -> None:
    """Copy the on-board demultiplex reports and run parameters to the reports directory.

    Args:
        fastq_list: On-board fastq list; the other report files in its directory are copied.
        rundir: Illumina run directory.
        reports_dir: Directory to copy the reports to.
    """
    os.makedirs(reports_dir, exist_ok=True)
    fastq_list_dir = os.path.dirname(fastq_list)
    for name in sorted(os.listdir(fastq_list_dir)):
        src = os.path.join(fastq_list_dir, name)
        if os.path.isfile(src) and not os.path.samefile(src, fastq_list) and name.endswith((".csv", ".json", ".txt")):
            shutil.copyfile(src, os.path.join(reports_dir, name))

    for name in ("RunInfo.xml", "RunParameters.xml"):
        src = os.path.join(rundir, name)
        if os.path.isfile(src):
            shutil.copyfile(src, os.path.join(reports_dir, name))


def main() -> None:
    """Stage the on-board FastQ files."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    args = parse_args()

    fastq_list = os.path.join(args.rundir, args.onboard_fastq_list)
    fastq_list_dir = os.path.dirname(fastq_list)
    fastq_dir = os.path.join(args.rundir, args.onboard_fastq_dir)
    try:
        sample_ids = read_sample_ids(args.samplesheet)
        if not sample_ids:
            raise StageError(f"No samples in '{args.samplesheet}'.")

        columns, rows = read_fastq_list(fastq_list)
        selected = select_rows(rows, sample_ids, fastq_list_dir, fastq_dir)
        staged = copy_fastqs(selected, args.outdir, args.threads)
        copy_reports(fastq_list, args.rundir, os.path.join(args.outdir, "Reports"))
    except (StageError, OSError, csv.Error, KeyError) as error:
        logger.error(error)
        sys.exit(1)

    with open(args.fastq_list, "w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(staged)

    logger.info("Staged %d rows for %d samples to '%s'.", len(staged), len(sample_ids), args.outdir)


if __name__ == "__main__":
    main()
