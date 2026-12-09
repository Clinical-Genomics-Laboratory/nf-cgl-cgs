process PARSE_SAMPLESHEETS {
    label 'process_low'

    container 'dockerreg01.accounts.ad.wustl.edu/cgl/pandas-excel@sha256:1958093220d5785115b73f69e0894b366f75fac646131e5394972ae68d9e4202'

    input:
    path(sheets    , stageAs: "input_sheets/*")
    path(qc_metrics, stageAs: "qc_metrics_sheets/*")

    output:
    path("${task.ext.prefix.id}.samplesheet.csv"), emit: samplesheet, optional: true
    path("${task.ext.prefix.id}.qc_metrics.csv") , emit: qc_metrics , optional: true
    path("versions.yml")                         , emit: versions

    when:
    task.ext.when == null || task.ext.when

    script:
    def prefix = task.ext.prefix
    def assay  = task.ext.assay ?: 'cGS'
    def inputs = sheets     ? "--inputs ${[sheets].flatten().join(' ')}"         : ""
    def qc     = qc_metrics ? "--qc_metrics ${[qc_metrics].flatten().join(' ')}" : ""
    """
    parse_samplesheets.py \\
        ${inputs} \\
        ${qc} \\
        --assay '${assay}' \\
        --prefix ${prefix.id} \\
        --outdir .

    cat <<-END_VERSIONS > versions.yml
    "${task.process}":
        python: \$(python3 --version 2>&1 | awk '{print \$2}')
    END_VERSIONS
    """

    stub:
    def prefix = task.ext.prefix
    def assay  = task.ext.assay ?: 'cGS'
    def inputs = sheets     ? "--inputs ${[sheets].flatten().join(' ')}"         : ""
    def qc     = qc_metrics ? "--qc_metrics ${[qc_metrics].flatten().join(' ')}" : ""
    """
    parse_samplesheets.py \\
        ${inputs} \\
        ${qc} \\
        --assay '${assay}' \\
        --prefix ${prefix.id} \\
        --outdir .

    cat <<-END_VERSIONS > versions.yml
    "${task.process}":
        python: \$(python3 --version 2>&1 | awk '{print \$2}')
    END_VERSIONS
    """
}
