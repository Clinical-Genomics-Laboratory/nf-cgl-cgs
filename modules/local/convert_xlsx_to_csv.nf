process CONVERT_XLSX_TO_CSV {
    tag "${meta.id}"
    label 'process_low'

    container 'dockerreg01.accounts.ad.wustl.edu/cgl/pandas-excel@sha256:1958093220d5785115b73f69e0894b366f75fac646131e5394972ae68d9e4202'

    input:
    tuple val(meta), path(spreadsheet)

    output:
    tuple val(meta), path("${prefix}.csv"), emit: csv
    path("versions.yml")                  , emit: versions

    when:
    task.ext.when == null || task.ext.when

    script:
    prefix = task.ext.prefix ?: meta.id
    """
    #!/usr/bin/env python3

    import platform
    import pandas as pd

    # Use the 'QC Metrics' sheet of QC metrics workbooks, otherwise the first sheet
    sheet_names = pd.ExcelFile("${spreadsheet}", engine="openpyxl").sheet_names
    sheet_name = "QC Metrics" if "QC Metrics" in sheet_names else 0

    # Skip a leading title row that starts with 'Run'
    first_column = str(pd.read_excel("${spreadsheet}", sheet_name=sheet_name, nrows=1, engine="openpyxl").columns[0])

    # Read cells as text so values such as indexes and IDs are not converted to numbers
    sheet = pd.read_excel(
        "${spreadsheet}",
        sheet_name=sheet_name,
        dtype=str,
        engine="openpyxl",
        skiprows=1 if first_column.startswith("Run") else 0,
    )
    sheet.to_csv("${prefix}.csv", index=False)

    # Output version information
    with open("versions.yml", "w") as f:
        f.write('"${task.process}":\\n')
        f.write(f"    python: {platform.python_version()}\\n")
        f.write(f"    pandas: {pd.__version__}\\n")
    """

    stub:
    prefix = task.ext.prefix ?: meta.id
    """
    #!/usr/bin/env python3

    import platform
    import pandas as pd

    # Use the 'QC Metrics' sheet of QC metrics workbooks, otherwise the first sheet
    sheet_names = pd.ExcelFile("${spreadsheet}", engine="openpyxl").sheet_names
    sheet_name = "QC Metrics" if "QC Metrics" in sheet_names else 0

    # Skip a leading title row that starts with 'Run'
    first_column = str(pd.read_excel("${spreadsheet}", sheet_name=sheet_name, nrows=1, engine="openpyxl").columns[0])

    # Read cells as text so values such as indexes and IDs are not converted to numbers
    sheet = pd.read_excel(
        "${spreadsheet}",
        sheet_name=sheet_name,
        dtype=str,
        engine="openpyxl",
        skiprows=1 if first_column.startswith("Run") else 0,
    )
    sheet.to_csv("${prefix}.csv", index=False)

    # Output version information
    with open("versions.yml", "w") as f:
        f.write('"${task.process}":\\n')
        f.write(f"    python: {platform.python_version()}\\n")
        f.write(f"    pandas: {pd.__version__}\\n")
    """
}
