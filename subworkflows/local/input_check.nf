/*
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
    IMPORT MODULES / SUBWORKFLOWS / FUNCTIONS
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
*/

include { CONVERT_XLSX_TO_CSV } from '../../modules/local/convert_xlsx_to_csv'
include { CREATE_FASTQ_LIST   } from '../../modules/local/create_fastq_list'
include { PARSE_SAMPLESHEETS  } from '../../modules/local/parse_samplesheets'
include { UPDATE_SAMPLE_NAME  } from '../../modules/local/update_sample_name'

/*
========================================================================================
    SUBWORKFLOW TO CHECK INPUTS
========================================================================================
*/

workflow INPUT_CHECK {

    take:
    input_files      //  string: Comma-separated paths to CLE run samplesheets
    qc_metrics_files //  string: Comma-separated paths to QC metrics sheets
    ch_fastq_list    //  channel: [ path(file) ]
    ch_bam_cram_list //  channel: [ path(file) ]

    main:
    ch_versions         = Channel.empty()
    ch_samples          = Channel.empty()
    ch_bam_cram_samples = Channel.empty()
    ch_samplesheet      = Channel.empty()
    ch_qc_metrics       = Channel.empty()

    /*
    ================================================================================
                        Check if batch name is part of Illumina run directory
    ================================================================================
    */

    if (params.batch_name && params.illumina_rundir && !params.validation_samples) {
        def dateMatch = params.batch_name.find(/(\d{4}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01]))/)
        if (dateMatch) {
            def runDirName   = new File(params.illumina_rundir).name
            def dateInRunDir = runDirName.split('_').any{ it.contains(dateMatch) }

            if (!dateInRunDir) {
                error "Date in batch name ('${dateMatch}') not found in Illumina run directory name ('${runDirName}'). Run directory parts checked: ${runDirName.split('_').join(', ')}. If this is a validation run, please set '--validation_samples' to true."
            }
        } else {
            error "Could not find an 8-digit date (YYYYMMDD) in '--batch_name ${params.batch_name}'. If this is a validation run, please set '--validation_samples' to true"
        }
    }

    /*
    ================================================================================
                        Process input samplesheets and QC metrics
    ================================================================================
    */

    if (input_files || qc_metrics_files) {
        def splitPaths = { it ? it.split(',').collect{ path -> path.trim() }.findAll() : [] }
        sheet_files      = splitPaths(input_files)
        qc_metrics_paths = splitPaths(qc_metrics_files)

        unsupported_files = (sheet_files + qc_metrics_paths).findAll{ !['.xlsx', '.csv', '.tsv'].any{ ext -> hasExtension(it, ext) } }
        if (unsupported_files) {
            error("Input sheets must end in '.{xlsx,csv,tsv}': ${unsupported_files.join(', ')}")
        }

        // Tag each sheet with its type so both types can share one conversion step
        ch_sheets = Channel.empty()
            .mix(
                sheet_files      ? Channel.fromPath(sheet_files, checkIfExists: true).map{ [ 'input', it ] }           : Channel.empty(),
                qc_metrics_paths ? Channel.fromPath(qc_metrics_paths, checkIfExists: true).map{ [ 'qc_metrics', it ] } : Channel.empty()
            )
            .map{ type, file -> [ [ id: file.baseName, type: type ], file ] }
            .branch{ meta, file ->
                xlsx: hasExtension(file, '.xlsx')
                text: true
            }

        //
        // MODULE: Convert XLSX sheets to CSV
        //
        CONVERT_XLSX_TO_CSV (
            ch_sheets.xlsx
        )
        ch_versions = ch_versions.mix(CONVERT_XLSX_TO_CSV.out.versions.first())

        ch_text_sheets = ch_sheets.text.mix(CONVERT_XLSX_TO_CSV.out.csv)

        //
        // MODULE: Keep assay rows of run samplesheets and QC metrics sheets
        //
        PARSE_SAMPLESHEETS (
            ch_text_sheets.filter{ meta, file -> meta.type == 'input' }.map{ meta, file -> file }.collect().ifEmpty([]),
            ch_text_sheets.filter{ meta, file -> meta.type == 'qc_metrics' }.map{ meta, file -> file }.collect().ifEmpty([])
        )
        ch_versions    = ch_versions.mix(PARSE_SAMPLESHEETS.out.versions)
        ch_samplesheet = PARSE_SAMPLESHEETS.out.samplesheet
        ch_qc_metrics  = PARSE_SAMPLESHEETS.out.qc_metrics
    }

    /*
    ================================================================================
                        Process input FastQ list
    ================================================================================
    */

    CREATE_FASTQ_LIST (
        ch_fastq_list
            .filter{ it != [] }
            .flatMap{
                def data = parseInputList(it)
                def requiredColumns = ['RGID', 'RGSM', 'RGLB', 'Lane', 'Read1File', 'Read2File']
                data.collect{
                    if (!it.keySet().containsAll(requiredColumns)) {
                        error("Missing required columns in input FastQ list!")
                    }

                    def R1 = file(it['Read1File'], checkIfExists: true)
                    def R2 = file(it['Read2File'], checkIfExists: true)

                    if (!params.validation_samples) {
                        def MIN_FASTQ_SIZE_BYTES = params.min_fastq_size * 1024 * 1024
                        if (R1.size() < MIN_FASTQ_SIZE_BYTES) {
                            error("FastQ file '${R1.name}' is ${R1.size()} bytes, less than ${params.min_fastq_size}MB minimum!")
                        }
                        if (R2.size() < MIN_FASTQ_SIZE_BYTES) {
                            error("FastQ file '${R2.name}' is ${R2.size()} bytes, less than ${params.min_fastq_size}MB minimum!")
                        }
                    }

                    def regexPattern = /\w\d{2}-\d+|\d*WCN-\d*CN\d*/
                    def matcher = it.RGSM =~ regexPattern
                    def acc = matcher.find() ? matcher.group(0) : it.RGSM
                    def meta = [
                        'id'  : it.RGSM,
                        'acc' : acc,
                        'RGSM': it.RGSM
                    ]

                    [ meta.acc, meta, [ R1, R2 ], it ]
                }
            }
            .groupTuple()
            .map{
                acc, metas, read_pairs, rows ->
                    // Sort so FastQ staging order and fastq list content are stable across runs
                    def entries = [ metas, read_pairs, rows ].transpose().sort{
                        entry -> [ entry[1][0].toString(), entry[2]['RGID'], entry[2]['Lane'] ].join('\t')
                    }

                    // Name the sample after the RGSM matching the accession, else the first RGSM alphabetically
                    def rgsms = entries.collect{ it[2]['RGSM'] }.unique().sort()
                    def rgsm  = rgsms.contains(acc) ? acc : rgsms[0]
                    def meta  = entries.find{ it[0].id == rgsm }[0]

                    // DRAGEN only aligns fastq list rows matching '--fastq-list-sample-id ${meta.id}', so set every
                    // row's RGSM to the sample ID to keep the FastQ files of all RGSMs in this accession
                    def other_samples = rgsms - meta.id
                    if (other_samples) {
                        log.warn("Accession '${acc}' has FastQ rows for RGSM ${other_samples}, which will be aligned as part of sample '${meta.id}'.")
                    }

                    [ meta, entries.collect{ it[1] }.flatten(), entries.collect{ it[2] + [ 'RGSM': meta.id ] } ]
            }
    )
    ch_versions = ch_versions.mix(CREATE_FASTQ_LIST.out.versions)
    ch_samples = ch_samples.mix(CREATE_FASTQ_LIST.out.samples)

    /*
    ================================================================================
                        Process input BAM/CRAM list
    ================================================================================
    */

    ch_bam_cram_samples = ch_bam_cram_samples.mix(
                            ch_bam_cram_list
                                .filter{ it != [] }
                                .flatMap{
                                    def data = parseInputList(it)

                                    // Verify CRAM reference file is provided if a CRAM file is in the input samplesheet
                                    if (data.any{ row -> row.containsKey('File') && hasExtension(row['File'], '.cram') } && !params.cram_reference) {
                                        error("A CRAM reference file must be provided when using a CRAM file as input.")
                                    }

                                    def requiredColumns = ['ID', 'File']
                                    data.collect{
                                        if (!it.keySet().containsAll(requiredColumns)) {
                                            error("Missing required columns in input BAM/CRAM list!")
                                        }

                                        def alignment_file = file(it['File'], checkIfExists: true)

                                        // Ensure BAM/CRAM size > min_bam_cram_size unless validation samples are used
                                        if (!params.validation_samples) {
                                            def MIN_BAM_CRAM_SIZE_BYTES = params.min_bam_cram_size * 1024 * 1024
                                            if (alignment_file.size() < MIN_BAM_CRAM_SIZE_BYTES) {
                                                error("BAM/CRAM file '${alignment_file.name}' is ${alignment_file.size()} bytes, less than ${params.min_bam_cram_size}MB minimum!")
                                            }
                                        }

                                        if (hasExtension(alignment_file, '.bam') || hasExtension(alignment_file, '.cram')) {
                                            def regexPattern = /\w\d{2}-\d+/
                                            def matcher = it['ID'] =~ regexPattern
                                            def acc = matcher.find() ? matcher.group(0) : it['ID']

                                            [ ["id": it['ID'], "acc": acc], alignment_file ]
                                        } else {
                                            error("Input file is not a BAM or CRAM file.")
                                        }
                                    }
                                }
                        )

    UPDATE_SAMPLE_NAME (
        ch_bam_cram_samples
    )
    ch_versions = ch_versions.mix(UPDATE_SAMPLE_NAME.out.versions)

    ch_samples = ch_samples.mix(
        UPDATE_SAMPLE_NAME.out.updated_alignment.map{ meta, alignment_file -> [ meta, [], [], alignment_file ] }
    )

    emit:
    samples         = ch_samples          // channel: [ val(meta), path(reads), path(fastq_list), path(alignment_file) ]
    samplesheet     = ch_samplesheet      // channel: [ path(file) ]
    qc_metrics      = ch_qc_metrics       // channel: [ path(file) ]
    versions        = ch_versions         // channel: [ path(file) ]

}

/*
========================================================================================
    FUNCTIONS
========================================================================================
*/

// Get file extension
def hasExtension(it, extension) {
    it.toString().toLowerCase().endsWith(extension.toLowerCase())
}

// Parse FastQ or BAM/CRAM list
def parseInputList(file) {
    def separator = hasExtension(file, '.tsv') ? '\t' : ','
    def lines = file.readLines()
    if (lines.isEmpty()) {
        return []
    }
    def headers = lines.first().split(separator) as List
    lines.drop(1).collect{ line ->
        [headers, line.split(separator)].transpose().collectEntries{ it }
    }
}
