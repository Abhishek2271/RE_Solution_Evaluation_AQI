#  AI-supported requirements engineering: a task-based evaluation from an industrial perspective

Selecting AI-based solutions for requirements engineering (RE) requires knowing which tasks they support and how they fit existing workflows. With solutions ranging from commercial platforms to open-source libraries, each covering only a subset of RE tasks, organisations face a selection problem when introducing them into their workflows. We present a task-based evaluation of current AI-based solutions for RE from the perspective of an industrial use case in automotive quality management. We evaluate 21 solutions against 22 RE tasks across five phases in 71 solution--task pairs, rate them on ten criteria, and derive task-specific recommendations. The evaluation shows that mature options exist mainly for elicitation, quality checks, and traceability, whereas support is thin for verification and validation. Workflow integration is a major constraint, as only a few solutions process heterogeneous source formats themselves or export results in a standard exchange format. In addition, only a small number of solutions have been tested on regulatory sources, and most mature solutions require a commercial licence. Based on the recommendations, we build a prototype pipeline, mainly from open-source components, that extracts, classifies, and formalises requirements from an industry standard document and monitors it for changes. 

The current repository provides:  
1. **the configurable workbook** (Evaluation_Workbook/WP3_evaluation_matrix.xlsx) and 
2. **the prototype pipeline** (code in the repo) for reuse

## The evaluation approach

The evaluation follows six steps (Figure 1). Each step is recorded in one or more tables of the evaluation workbook. Every entry, rating, and rationale is provided in the workbook. Hence, each recommendation can be traced back to the evidence behind it, and the evaluation can be repeated when solutions are added or updated.

1.	**Task reference.** The 22 RE tasks in five phases are the reference to which all solutions are mapped (RE Phase sheet, workbook Table 1).
2.	**Solutions catalogue.** Candidate solutions are collected and described with a common set of attributes (Solution Catalogue, workbook Table 2).
3.	**Qualitative evaluation.** Each included solution is assessed based on its strengths, limitations, domain suitability, among others (Evaluation Matrix, workbook Table 3), and the resulting task coverage is summarized (Coverage Grid, workbook Table 4).
4.	**Criteria rating.** Each solution is rated against ten criteria (Selection Criteria, workbook Table 5), either per solution-task pair (workbook Table 6) or per solution (workbook Table 7). Table 5 also allows users to provide weights to defined criteria, higher weights mean the criterion rating influences the final score more.
5.	**Filtering, scoring and ranking.** For each task, the solutions that pass the filter criteria (partial/full fit and Research prototype/ mature solution) are scored and ranked (Scoring Table, workbook Table 8).
6.	**Recommendation.** The best-ranked candidates (top 3) and a coverage status are reported for each task (Recommendation, workbook Table 9).

<p align="center">
  <img src="./_images/eval_process.png" alt="The six-step evaluation process. The table numbers correspond to the tables in the workbook">
  <br>
  <em>Figure 1. The six-step evaluation process. The table numbers correspond to the tables in the workbook.</em>
</p>

The **User_Guide.docx** explains in detail about how to use the workbook tables and get scoring, ranking, and recommendations.

## Prototype pipeline

<p align="center">
  <img src="./_images/workflow.png" alt="Pipeline execution stages.">
  <br>
  <em>Figure 2. Pipeline execution stages.</em>
</p>


To assess whether the method's recommendations can be put into practice, we implement a Python-based prototype pipeline built mainly from the recommended solutions. Since we publish the pipeline as code, we use mainly open-source software. The pipeline does not cover all 22 RE tasks; we only choose tasks that address the main needs of the use case: requirement extraction, classification , structuring, and change management. 

Figure 2 shows the current implementation of the pipeline. 

The pipeline executes in four stages:
1. **Conversion.** Docling converts the PDF into structured text in JSON format, which we group by numbered clause. This yielded 111 normative clauses.
2. **Extraction and classification.** LangExtract extracted 466 atomic requirement statements from the clauses. Each statement is labelled with the modal verb used in the source (for example, shall, shall not, should) and its requirement type (for example, binding, recommended, optional), and is linked to its source clause as evidence.
3. **Structuring and formalisation.** The natural language requirements are translated into LESS-formatted requirements. Language for Embedded Safety and Security (LESS) is a domain-specific language for expressing requirements. Thus, the requirements are formalised and machine-readable and can therefore serve as input for verification and validation activities like technical specification creation. For 50 of the 466 statements, the translation produced syntactically invalid LESS requirements; the remaining 416 requirements were syntactically valid.
4. **Change monitoring.** The monitoring service polls the source location at a defined interval. When a new PDF appears in the location or an existing one changes, Docling parses it, and the service compares the extracted numbered clauses with the previous version to find new or changed clauses. Since every generated requirement is linked to its source clause, changed clauses are traced to the requirements they affect. The service then lists the impacted requirements.

### Running the prototype
The application provides a web interface which can be use to:
1. Upload input documents (currently on pdf is supported),
2. Start processing (extract text, generate requirements),
3. View generated requirements along with evidence text,
4. Convert requirements to LESS
5. View converted requirements

#### To run the web application:
1. Install all dependencies:  
```bash
python -m pip install -r requirements.txt
```

2. Start web service:  
```bash
python -m requirements_web_ui --port 8766
```

**Extraction and LESS generation require a valid OpenRouter API key and model configuration in .env**

## Generate your coverage grid.

Below is a sample coverage grid generated within our use case

<p align="center">
  <img src="./_images/coverage_grid.png" alt="Solution--task coverage.">
  <br>
  <em>Figure 3. solution-task coverage heat map.</em>
</p>


You can generate these grids by using your evaluation workbook.

#### Steps:
1. goto /Graphics/CoverageGrid
2. Execute python command:  
```bash
Python coverage_grid.py WP3_evaluation_matrix.xlsx
```