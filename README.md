# Source-bound graphical abstract Skill

A compact, deterministic workflow in which the Agent makes the source-bound scientific choices and the renderer handles layout, editable SVG generation, export, and mechanical verification. It supports new four-panel abstracts and ID-addressed edits to existing SVG artwork. No scientific content or formal benchmark output is bundled.

## Invocation

```bash
python3 run.py --case /input/case.json --out /app/output
# Read the task, source_index.json, and extracted sources; then create /app/work/content.json.
python3 run.py --case /input/case.json --out /app/output --content /app/work/content.json
```

One invocation handles one case. The default work directory is the sibling of the output directory named `work`; override it with `--work`. The first command writes an `incomplete` result, environment probe, source inventory, and text extracts. The second command renders and verifies the supplied content model.

For another installation location, replace `/app/output` with any writable output directory. No runtime installation, network service, external model call, or API credential is required.

## Content model

See [schema](schema/content.schema.json) and the explicitly synthetic [minimal example](examples/README.md). A generation model contains:

- `title`, canvas/export preferences, and `mode: generate`;
- exactly four panels (`problem`, `method`, `result`, `conclusion`), each with one claim and no more than three independent visual elements;
- source-bound entities/relations with existing same-panel item IDs and, where appropriate, a real `bar`, `line`, or `scatter` chart; a chart occupies its whole panel rather than silently displacing items;
- `evidence` entries with stable source IDs, locators and verbatim quotes;
- optional `contract_values` for case-specific keys that cannot be inferred safely;
- optional explicit derived values, uncertainty, and changes.

The renderer writes legend definitions from `encodings.json`; colors are checked and, if necessary, replaced to keep adjacent used category grayscale levels at least 0.12 apart under the reported Rec. 709 luma formula. Relation styles are shared between artwork and legends, and edges stop at actual item bounds. Panel/item IDs, evidence IDs, and source hashes are embedded in the SVG metadata. No coordinate-based scientific scale is invented: a line requires `length_pt` and a validated geometric mapping whose positive source value matches the label, with a positive multiplier and zero offset; otherwise only the sourced scale label is shown. Every data-map mark resolves to an actual SVG element ID.

A result-panel chart treats the chart as one visual element, not each datum as a separate panel element. Every plotted mark receives a `data_map.json` record with its series, original values, unit and evidence links. Error bars and significance marks are not synthesized.

## Source-preserving SVG edits

Use `mode: edit` and supply:

```json
{
  "mode": "edit",
  "edit": {
    "source_svg": "/input/figure.svg",
    "operations": [
      {"op": "set_text", "target": "label-control", "value": "Corrected label", "evidence_ids": ["E1"]},
      {"op": "set_attribute", "target": "bar-control", "name": "height", "value": "84", "mapping": {"source_value": 42, "scale": 2, "offset": 0}, "evidence_ids": ["E2"]}
    ]
  }
}
```

This is an edit-model fragment; the complete model must also contain the actual `E1`/`E2` evidence records and their verbatim locators. Numeric geometry uses `mapping` to distinguish the source datum from its display scale. `contract_values` and uncertainty/change records are optional.

Supported operations are `set_text`, `set_attribute`, `remove`, and `add_text`. Targets are existing element IDs; `add_text` attaches to an existing parent ID. The checker compares every original node's tag, attributes, text and tail except within explicitly changed subtrees, and verifies designated `preserve_ids`. It refuses duplicate/missing IDs, edits the original `tspan` carrier to preserve all presentation attributes, resolves inherited text geometry, audits edited text size/canvas bounds, and records before/after values. Explicit new text outside the canvas or below 7 pt fails; inherited/transformed source geometry that cannot be measured reliably and legacy small text produce an explicit warning requiring visual review. A missing editable source is not silently replaced with a new design.

## Runtime outputs

- `graphical_abstract.svg`, `graphical_abstract.pdf`, `graphical_abstract.png`, `preview_gray.png`
- `result.json`, `panels.json`, `encodings.json`, `graph.json`, `evidence.json`, `data_map.json`
- `layout_report.json`, `export_report.json`, `probe.json`, `brief.json`
- `/app/work/source_index.json` and bounded source extracts under `/app/work/sources/`

`result.json` includes the case ID, separate parsing and completion states, artifacts, source versions, evidence checks, verification results, uncertainties, changes, and all discoverable `output_contract` keys at the root. Unknown contract keys remain explicit missing information until supplied through `contract_values`; protected identity, status, evidence and artifact fields cannot be overwritten this way. Nested contract types/constraints are checked recursively. `complete` requires every mechanical check to pass, while `parse.status` remains an independent report of input extraction.

Numeric text is compared as complete numeric tokens, so a value of `5` cannot be supported by `50`. Derived values must match the displayed mark. CSV/XLSX row-column and cell locators, PDF pages and JSON fields constrain the actual quote search. The artifact file list records byte counts and SHA-256 hashes for this run's SVG and all available exports; implementation and input content hashes support repetition checks.

## Dependencies and fallbacks

Python 3 uses the standard library for case handling, SVG construction/editing, JSON checks and PNG metadata. Extraction uses installed tools/libraries when available: `pdftotext`, `mutool` or PyMuPDF for PDFs; OpenPyXL or direct OOXML parsing for spreadsheets; ZIP/XML extraction for Office text.

SVG-to-PDF export tries CairoSVG, `rsvg-convert`, LibreOffice, then PyMuPDF. PDF rasterization tries Poppler, MuPDF, PyMuPDF, then direct CairoSVG. Pillow improves raster and grayscale inspection but is not required for SVG generation. Font discovery uses `fc-match`/`fc-list`; FontTools checks codepoint coverage when available and drives a glyph-compatible fallback. The actual backend, font, failures, PDF dimensions/font embedding and PNG DPI are recorded rather than assumed. Shared source-extraction time is bounded and failures degrade to explicit partial output.

## Scope and maintenance

This package does not perform statistical reanalysis, infer missing experiments, or guarantee semantic correctness from file names. The Agent must inspect the cited source and resolve entity or relation ambiguity; unverifiable claims belong in `uncertainty` or `missing_information`. The renderer is intentionally limited to a small four-panel grammar to remain readable and fast. Keep schema, examples and code changes synchronized, and run both the synthetic generation example and an ID-addressed SVG edit regression before publishing changes.
