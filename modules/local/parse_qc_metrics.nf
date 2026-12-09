process PARSE_QC_METRICS {
    label 'process_low'

    container 'dockerreg01.accounts.ad.wustl.edu/cgl/pandas-excel@sha256:1958093220d5785115b73f69e0894b366f75fac646131e5394972ae68d9e4202'

    input:
    path(qc_metrics)
    path(single_sample_metrics), stageAs: "single_sample_metrics/"
    path(joint_sample_metrics) , stageAs: "joint_sample_metrics/"

    output:
    path("*.xlsx")      , emit: qc_metrics
    path("*Genoox.xlsx"), emit: genoox_metrics, optional: true
    path("versions.yml"), emit: versions

    when:
    task.ext.when == null || task.ext.when

    script:
    def prefix         = task.ext.prefix
    def qc_metrics_arg = qc_metrics ? "--qc_metrics ${[qc_metrics].flatten().join(' ')}" : ""
    """
    # Remove single sample metrics if joint called metrics
    if [[ -d joint_sample_metrics ]]; then
        find -L joint_sample_metrics \\
            -type f \\
            -exec basename "{}" \\; \\
            | while read file; do
                if [[ -f "single_sample_metrics/\${file}" ]]; then
                    rm "single_sample_metrics/\${file}"
                fi
            done
    fi

    # Create metric summary files
    parse_qc_metrics.py \\
        ${qc_metrics_arg} \\
        --inputdir \$PWD \\
        --outdir \$PWD \\
        --prefix ${prefix.id}

    cat <<-END_VERSIONS > versions.yml
    "${task.process}":
        python: \$(python3 --version 2>&1 | awk '{print \$2}')
    END_VERSIONS
    """

    stub:
    def prefix         = task.ext.prefix
    def qc_metrics_arg = qc_metrics ? "--qc_metrics ${[qc_metrics].flatten().join(' ')}" : ""
    """
    # Remove single sample metrics if joint called metrics
    if [[ -d joint_sample_metrics ]]; then
        find -L joint_sample_metrics \\
            -type f \\
            -exec basename "{}" \\; \\
            | while read file; do
                if [[ -f "single_sample_metrics/\${file}" ]]; then
                    rm "single_sample_metrics/\${file}"
                fi
            done
    fi

    # Create metric summary files
    parse_qc_metrics.py \\
        ${qc_metrics_arg} \\
        --inputdir \$PWD \\
        --outdir \$PWD \\
        --prefix ${prefix.id}

    cat <<-END_VERSIONS > versions.yml
    "${task.process}":
        python: \$(python3 --version 2>&1 | awk '{print \$2}')
    END_VERSIONS
    """
}
