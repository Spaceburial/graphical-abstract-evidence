---
name: sourcebound-graphical-abstract
description: Create or source-preservingly edit an editable scientific graphical abstract from supplied papers, records, data, or SVG artwork. Reads /input/case.json and writes /app/output/result.json, layered SVG, PDF, 300 dpi PNG, evidence mappings, and export checks.
---

## Workflow
1. Read `/input/task.md`, `/input/case.json`, its full `output_contract`, and actual input files. Never infer scientific content from a field or file label.
2. Bootstrap with `python3 /skills/weekly-skill/run.py --case /input/case.json --out /app/output`. Read `/app/work/source_index.json`, extracted sources, `/app/output/probe.json`, and the task; inspect original PDFs/images when extraction is insufficient.
3. Apply scientific judgement to write `/app/work/content.json` using `schema/content.schema.json` and the illustrative example. Do not copy example content. Generation uses exactly four roles: problem, method, result, conclusion; each has one concise claim and at most three visual elements. A chart occupies its whole panel: do not combine it with items/relations. Relation endpoints must be IDs of items in the same panel. For an existing SVG edit, use `mode: edit` and ID-addressed operations instead of redrawing it.
4. Bind every scientific claim, entity, relation, number, and edit to source IDs with verbatim quotes and page/row/field locators; this includes scientific numbers in titles, zones, axes and series names. Evidence is judged by element coverage, not record count. Charts use actual supplied values and units; derived values require an explicit formula. Put exact values for unusual contract keys in `contract_values`.
5. Finalize with `python3 /skills/weekly-skill/run.py --case /input/case.json --out /app/output --content /app/work/content.json`. The renderer creates `panels.json`, `encodings.json`, `graph.json`, `evidence.json`, `data_map.json`, and the artwork exports.
6. Read `result.json` and `layout_report.json`; inspect the PNG and gray preview. Correct failed checks or source mappings and rerun. Do not merely change a status field.
7. Finish only after the editable SVG, one-page PDF, 300 dpi PNG, grayscale preview, source mappings, change log, and all original contract fields are present. Otherwise retain the honest partial/blocked result and identify the exact limitation.

## Validation
- Four roles and reading order are complete for generation; every key visual has valid evidence.
- Quotes occur in their cited source, page/row constraints hold, and displayed numbers are source-backed or reproducibly derived.
- Legends are generated from encodings; adjacent category grayscale levels differ by at least 12%; relation lines terminate at actual node bounds.
- Text remains live `<text>` in named SVG layers with stable element IDs; edited non-target SVG nodes are preserved, and edited text is checked for minimum size and canvas bounds.
- A scale line requires `length_pt` plus a validated `{source_value, scale, offset}` mapping: positive source/multiplier, zero offset, and source value equal to a label number. A sourced scale label without a calibrated line is permitted.
- Minimum text is 7 pt, content has no detected overflow/overlap, and measured white space is at least 8%.
- PDF has one page with embedded fonts where inspectable; PNG has the requested raster size/DPI and is non-blank; previews reflect the same SVG.
- `parse.status` and `case_status` are independent; every `output_contract` key is mirrored at the result root.

## Failure modes
| Symptom | Action |
|---|---|
| Required source or scientific value absent | Record `missing_information`, use blocked/incomplete, and do not invent a figure. |
| Scanned PDF or ambiguous image | Use available OCR/visual inspection; otherwise state the unresolved source range. |
| Invalid quote/number or unresolved contract key | Correct `content.json`/`contract_values`, then rerun. |
| Text overflow or weak grayscale contrast | Shorten/reposition text; let the renderer replace unsafe category colors and record the change. |
| Font or exporter unavailable | Use the recorded fallback chain; retain SVG and honestly mark any unavailable export. |
| Source SVG lacks required IDs | Report the exact edit as blocked rather than replacing the whole source. |

## Budget
One case per invocation. Bootstrap early, use deterministic local processing, avoid runtime downloads/API calls, and allow at most a few targeted rerenders within the 900 s / 64-request case budget.
