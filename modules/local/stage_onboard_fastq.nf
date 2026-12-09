process STAGE_ONBOARD_FASTQ {
    tag "${task.ext.prefix.id}"
    label 'process_low'
    label 'process_long'

    container 'dockerreg01.accounts.ad.wustl.edu/cgl/pandas-excel@sha256:1958093220d5785115b73f69e0894b366f75fac646131e5394972ae68d9e4202'

    input:
    tuple val(meta), path(samplesheet), path(illumina_run_dir)

    output:
    tuple val(meta), path("fastq_list.scratch.csv"), emit: fastq_list
    path("${task.ext.prefix.id}/*")                , emit: demux_files
    path("versions.yml")                           , emit: versions

    when:
    task.ext.when == null || task.ext.when

    script:
    def prefix = task.ext.prefix
    """
    stage_onboard_fastq.py \\
        --rundir ${illumina_run_dir} \\
        --samplesheet ${samplesheet} \\
        --onboard_fastq_list "${params.onboard_fastq_list}" \\
        --onboard_fastq_dir "${params.onboard_fastq_dir}" \\
        --outdir "${prefix.id}" \\
        --fastq_list fastq_list.scratch.csv \\
        --threads ${task.cpus}

    cat <<-END_VERSIONS > versions.yml
    "${task.process}":
        python: \$(python3 --version 2>&1 | awk '{print \$2}')
    END_VERSIONS
    """

    stub:
    def prefix = task.ext.prefix
    """
    mkdir -p "${prefix.id}/Reports"
    touch "${prefix.id}/Reports/Demultiplex_Stats.csv"
    echo "RGID,RGSM,RGLB,Lane,Read1File,Read2File" > fastq_list.scratch.csv

    cat <<-END_VERSIONS > versions.yml
    "${task.process}":
        python: \$(python3 --version 2>&1 | awk '{print \$2}')
    END_VERSIONS
    """
}
