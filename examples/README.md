# Minimal synthetic example

**This is an interface example, not a formal case result and not real experimental data.** The values exist only to demonstrate source-bound inputs and mechanical checks.

From the package root, run:

```bash
python3 run.py --case examples/case.json --out /tmp/ga-example-output --work /tmp/ga-example-work
python3 run.py --case examples/case.json --out /tmp/ga-example-output --work /tmp/ga-example-work --content examples/content.json
```

The command reads `material.md` as `S1` (the other clearly marked interface-example files are excluded or inventoried as inputs, not treated as scientific evidence). `content.json` illustrates four panel roles, two method entities plus an assay, two actual chart marks, evidence locators, and explicit values for the case-specific contract. Generated files are runtime artifacts and intentionally are not stored in this repository.

Expected successful output includes `graphical_abstract.svg`, `graphical_abstract.pdf`, `graphical_abstract.png` at 300 dpi, `preview_gray.png`, `result.json`, `panels.json`, `encodings.json`, `evidence.json`, `data_map.json`, and verification reports. If an exporter is unavailable on a particular machine, the output is partial and the failed check explains what is missing.
