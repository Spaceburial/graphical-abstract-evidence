#!/usr/bin/env python3
import argparse
import copy
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import time
import traceback
import xml.etree.ElementTree as ET

from lib.caseio import (
    case_identifier,
    discover_files,
    environment_probe,
    extract_sources,
    find_contract,
    find_task,
    read_json,
    sha256_file,
    write_json,
)
from lib.evidence import verify_derived_values, verify_evidence, verify_visual_evidence
from lib.export import export_artwork
from lib.fonts import resolve_font
from lib.svg import apply_svg_edits, render_graphical_abstract
from lib.verify import (
    check,
    failed_checks,
    not_applicable,
    validate_content_shape,
    verify_encodings,
    verify_exports,
    verify_edited_text,
    verify_layout,
    verify_svg,
)

RESERVED_CONTRACT_VALUES = {"case_status", "parse", "verification", "missing_information", "evidence", "source_versions"}


def implementation_digest():
    root = Path(__file__).resolve().parent
    files = [root / "run.py", root / "templates" / "layout.json"] + sorted((root / "lib").glob("*.py"))
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def normalized_key(value):
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def reserved_contract_name(name):
    return name in RESERVED_CONTRACT_VALUES or normalized_key(name) in {"caseid", "status", "casestatus", "parse", "parsestatus", "verification", "evidence", "missinginformation", "sourceversions", "editablesource", "editablesvg", "svg", "pdf", "png", "figuresvg", "figurepdf", "figurepng", "exports", "preview", "graypreview", "previewgray"}


def field_specs(contract):
    specs = []

    def visit(value):
        if isinstance(value, list):
            for item in value:
                if isinstance(item, str):
                    specs.append((item, {}))
                elif isinstance(item, dict):
                    name = next((item[key] for key in ("name", "key", "field", "id") if isinstance(item.get(key), str)), None)
                    if name:
                        specs.append((name, item))
                    else:
                        visit(item)
            return
        if not isinstance(value, dict):
            return
        if isinstance(value.get("properties"), dict):
            required = set(value.get("required", [])) if isinstance(value.get("required"), list) else set()
            for name, descriptor in value["properties"].items():
                entry = dict(descriptor) if isinstance(descriptor, dict) else {}
                if name in required:
                    entry["required"] = True
                specs.append((name, entry))
            return
        for key in ("fields", "outputs", "required_fields", "required"):
            if key in value and isinstance(value[key], (list, dict)):
                before = len(specs)
                visit(value[key])
                if len(specs) > before:
                    return
        name = next((value[key] for key in ("name", "key", "field") if isinstance(value.get(key), str)), None)
        if name:
            specs.append((name, value))
            return
        metadata = {"$schema", "title", "description", "type", "required", "additionalProperties", "items"}
        for key, descriptor in value.items():
            if key not in metadata:
                specs.append((key, descriptor if isinstance(descriptor, dict) else {"description": str(descriptor)}))

    visit(contract)
    unique = []
    seen = set()
    for name, descriptor in specs:
        if name not in seen:
            unique.append((name, descriptor))
            seen.add(name)
    return unique


def type_matches(value, descriptor):
    if not isinstance(descriptor, dict):
        return True
    if "enum" in descriptor and value not in descriptor["enum"]:
        return False
    expected = descriptor.get("type")
    if isinstance(expected, list):
        return any(type_matches(value, {**descriptor, "type": entry}) for entry in expected)
    if expected:
        mapping = {
            "string": lambda v: isinstance(v, str) and bool(v.strip()),
            "array": lambda v: isinstance(v, list),
            "object": lambda v: isinstance(v, dict),
            "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v),
            "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
            "boolean": lambda v: isinstance(v, bool),
        }
        validator = mapping.get(expected)
        if validator and not validator(value):
            return False
    if isinstance(value, str):
        if descriptor.get("pattern") and not re.search(descriptor["pattern"], value):
            return False
        if "minLength" in descriptor and len(value) < descriptor["minLength"]:
            return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in descriptor and value < descriptor["minimum"]:
            return False
    if isinstance(value, list):
        if "minItems" in descriptor and len(value) < descriptor["minItems"]:
            return False
        if isinstance(descriptor.get("items"), dict) and not all(type_matches(item, descriptor["items"]) for item in value):
            return False
    if isinstance(value, dict):
        if any(name not in value for name in descriptor.get("required", [])):
            return False
        if isinstance(descriptor.get("properties"), dict):
            for name, child_descriptor in descriptor["properties"].items():
                if name in value and not type_matches(value[name], child_descriptor):
                    return False
    return True


def infer_value(name, descriptor, result):
    if name in result and result[name] not in (None, "", []):
        return result[name]
    key = normalized_key(name)
    artifact = result.get("artifact", {})
    direct = {
        "caseid": result.get("case_id"),
        "id": result.get("case_id"),
        "status": result.get("case_status"),
        "casestatus": result.get("case_status"),
        "completionstatus": result.get("case_status"),
        "parse": result.get("parse"),
        "parsestatus": result.get("parse", {}).get("status"),
        "editablesource": artifact.get("editable_source"),
        "editablesvg": artifact.get("editable_source"),
        "svg": artifact.get("editable_source"),
        "sourcefile": artifact.get("editable_source"),
        "exports": artifact.get("exports"),
        "outputfiles": artifact.get("exports"),
        "files": artifact.get("exports"),
        "preview": artifact.get("preview"),
        "png": artifact.get("preview"),
        "figurepng": artifact.get("preview"),
        "pdf": "graphical_abstract.pdf" if "graphical_abstract.pdf" in artifact.get("exports", []) else None,
        "figurepdf": "graphical_abstract.pdf" if "graphical_abstract.pdf" in artifact.get("exports", []) else None,
        "graypreview": artifact.get("gray_preview"),
        "previewgray": artifact.get("gray_preview"),
        "evidence": result.get("evidence"),
        "sourcemap": result.get("evidence"),
        "evidencemap": result.get("evidence"),
        "provenance": result.get("evidence"),
        "sourceversions": result.get("source_versions"),
        "sources": result.get("source_versions"),
        "verification": result.get("verification"),
        "checks": result.get("verification"),
        "exportchecks": result.get("verification"),
        "changelog": result.get("change_log"),
        "changes": result.get("change_log"),
        "missinginformation": result.get("missing_information"),
        "uncertainty": result.get("uncertainty"),
        "limitations": result.get("uncertainty"),
        "panels": result.get("panels"),
        "encodings": result.get("encodings"),
        "legend": result.get("encodings"),
        "datamap": result.get("data_map"),
        "graph": result.get("panels"),
        "mainresult": artifact.get("editable_source"),
        "answer": artifact.get("editable_source"),
    }
    if key in direct:
        return direct[key]
    if "svg" in key or ("editable" in key and "source" in key):
        return artifact.get("editable_source")
    if "gray" in key and ("png" in key or "preview" in key):
        return artifact.get("gray_preview")
    if "png" in key or key.endswith("preview"):
        return artifact.get("preview")
    if "pdf" in key:
        return "graphical_abstract.pdf" if "graphical_abstract.pdf" in artifact.get("exports", []) else None
    if "evidence" in key or "provenance" in key:
        return result.get("evidence")
    if "verif" in key or "check" in key:
        return result.get("verification")
    if "encoding" in key or "legend" in key:
        return result.get("encodings")
    if "panel" in key:
        return result.get("panels")
    if "change" in key:
        return result.get("change_log")
    return None


def mirror_contract(result, contract, supplied):
    unresolved = []
    mismatches = []
    result["output_contract"] = contract
    for name, descriptor in field_specs(contract):
        value = supplied.get(name) if name in supplied and not reserved_contract_name(name) else None
        if value is None:
            value = infer_value(name, descriptor, result)
        if value is None:
            reason = "no source-bound value inferred; supply this exact key through content.contract_values"
            value = {"missing_information": {"field": name, "reason": reason}}
            unresolved.append(name)
        result[name] = value
        if not unresolved or name not in unresolved:
            if not type_matches(value, descriptor):
                mismatches.append({"field": name, "expected": descriptor.get("type"), "observed": type(value).__name__})
    for name, value in supplied.items():
        if not reserved_contract_name(name):
            result.setdefault(name, value)
    return result, unresolved, mismatches


def canvas_from_svg(path, content):
    if content.get("canvas", {}).get("width_mm") and content.get("canvas", {}).get("height_mm"):
        return [float(content["canvas"]["width_mm"]), float(content["canvas"]["height_mm"])]
    import xml.etree.ElementTree as ET
    root = ET.parse(path).getroot()
    viewbox = [float(value) for value in re.split(r"[ ,]+", root.attrib.get("viewBox", "").strip()) if value] if root.attrib.get("viewBox") else []
    dimensions = []
    for attribute in ("width", "height"):
        raw = root.attrib.get(attribute, "")
        match = re.fullmatch(r"\s*([0-9.]+)\s*(mm|cm|in|pt|px)?\s*", raw)
        if not match:
            dimensions.append(None)
            continue
        value, unit = float(match.group(1)), match.group(2) or "px"
        factor = {"mm": 1, "cm": 10, "in": 25.4, "pt": 25.4 / 72, "px": 25.4 / 96}[unit]
        dimensions.append(value * factor)
    if dimensions[0] is None:
        dimensions[0] = 180.0
    if dimensions[1] is None:
        dimensions[1] = dimensions[0] * viewbox[3] / viewbox[2] if len(viewbox) == 4 and viewbox[2] else dimensions[0] * 2 / 3
    return dimensions


def content_text(content):
    chunks = []
    def collect(value):
        if isinstance(value, str):
            chunks.append(value)
        elif isinstance(value, dict):
            for child in value.values():
                collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)
    collect(content.get("title", ""))
    collect(content.get("subtitle", ""))
    collect(content.get("panels", []))
    collect(content.get("encodings", []))
    for operation in content.get("edit", {}).get("operations", []):
        if operation.get("op") in {"set_text", "add_text"}:
            chunks.append(str(operation.get("value", "")))
    if str(content.get("language", "")).lower().startswith("zh"):
        chunks.append("问题 方法 结果 结论")
    return "\n".join(chunks)


def base_result(case_id, parse, contract, source_index, task_path):
    return {
        "case_id": case_id,
        "parse": parse,
        "case_status": "incomplete",
        "artifact": {"editable_source": "", "exports": [], "preview": "", "gray_preview": ""},
        "input": {"task_file": str(task_path) if task_path else None},
        "source_versions": [{key: entry.get(key) for key in ("source_id", "name", "path", "sha256", "bytes", "status", "extractor")} for entry in source_index],
        "panels": [],
        "encodings": [],
        "evidence": [],
        "derived_values": [],
        "data_map": [],
        "verification": [],
        "change_log": [],
        "missing_information": [],
        "uncertainty": [],
        "output_contract": contract,
    }


def finalize(path, result, contract, supplied, started):
    # Intermediate snapshots must not leave stale failures in the live result.
    result = copy.deepcopy(result)
    provisional = result["case_status"]
    result, unresolved, mismatches = mirror_contract(result, contract, supplied)
    coverage_detail = {"fields": [name for name, _ in field_specs(contract)], "unresolved": unresolved, "type_mismatches": mismatches}
    if field_specs(contract):
        result["verification"].append(check("all output_contract fields mirrored with valid values", not unresolved and not mismatches, coverage_detail))
    else:
        result["verification"].append(not_applicable("all output_contract fields mirrored with valid values", "no machine-readable field names discovered; raw contract is retained"))
    if unresolved or mismatches:
        result["case_status"] = "incomplete" if provisional != "blocked" else "blocked"
        for name in unresolved:
            result["missing_information"].append({"field": name, "reason": "unresolved output_contract key"})
        for mismatch in mismatches:
            result["missing_information"].append({"field": mismatch["field"], "reason": "output_contract value type mismatch", "detail": mismatch})
    if failed_checks(result["verification"]) and result["case_status"] == "complete":
        result["case_status"] = "incomplete"
    # Refresh status-like contract aliases after all checks without replacing real evidence.
    for name, _ in field_specs(contract):
        if normalized_key(name) in {"status", "casestatus", "completionstatus"}:
            result[name] = result["case_status"]
    result["runtime"] = {"elapsed_seconds": round(time.monotonic() - started, 3), "renderer": "deterministic local SVG pipeline", "external_api_calls": 0, "implementation_sha256": implementation_digest()}
    write_json(path, result)
    return result


def run(args):
    started = time.monotonic()
    out = Path(args.out).resolve()
    work = Path(args.work).resolve() if args.work else out.parent / "work"
    out.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    environment_probe(out)
    case_path = Path(args.case).resolve()
    contract_path = Path(args.content).resolve() if args.content else None
    case = {}
    parse_errors = []
    try:
        case = read_json(case_path)
        if not isinstance(case, dict):
            raise ValueError("case.json root must be an object")
    except Exception as exc:
        parse_errors.append("case.json: " + str(exc))
        case_path = Path(args.case)
    has_case_id = any(isinstance(case.get(key), (str, int)) and str(case.get(key)).strip() for key in ("case_id", "caseId", "id", "identifier"))
    case_id = case_identifier(case, case_path) if case and has_case_id else "unknown_case"
    if case and not has_case_id:
        parse_errors.append("case_id/caseId/id/identifier is missing")
    task_path = find_task(case, case_path) if case else None
    contract = find_contract(case)
    write_json(work / "contract.json", contract)
    if task_path and task_path.is_file():
        (work / "task_snapshot.md").write_text(task_path.read_text(encoding="utf-8-sig"), encoding="utf-8")
    else:
        parse_errors.append("task.md not found")
    files = discover_files(case, case_path, task_path, [contract_path]) if case else []
    if not files:
        # Embedded-only cases remain citable instead of being mistaken for empty input.
        files = [path for path in (case_path, task_path) if path and Path(path).is_file()]
    source_index, source_notes = extract_sources(files, work)
    parse_status = "failed" if not case else "partial" if parse_errors or source_notes or not source_index else "ok"
    parse = {"status": parse_status, "notes": parse_errors + source_notes}
    result = base_result(case_id, parse, contract, source_index, task_path)
    result["input"]["case_file"] = str(case_path)
    if case_path.is_file():
        result["input"]["case_sha256"] = sha256_file(case_path)
    result["verification"].append(check("case JSON parses", bool(case), parse))
    result["verification"].append(check("task file present", bool(task_path and task_path.is_file()), str(task_path) if task_path else "task.md not found"))
    result["verification"].append(check("original case identifier available", has_case_id, case_id))
    result["verification"].append(check("source inventory constructed", bool(source_index), {"sources": len(source_index), "notes": source_notes}))
    initial_blocking = []
    if not case:
        initial_blocking.append("case JSON could not be parsed")
    if not has_case_id:
        initial_blocking.append("original case_id is missing")
        result["missing_information"].append({"field": "case_id", "reason": "case JSON has no usable identifier"})
    brief = {"case_id": case_id, "task_file": str(task_path) if task_path else None, "output_contract": contract, "default_canvas_mm": [180, 120], "default_dpi": 300, "status": "awaiting source-bound content model"}
    write_json(out / "brief.json", brief)
    finalize(out / "result.json", result, contract, {}, started)
    if not args.content:
        result["missing_information"].append({"field": "content", "reason": "bootstrap complete; Agent must create content.json from actual sources"})
        result["case_status"] = "blocked" if initial_blocking else "incomplete"
        final = finalize(out / "result.json", result, contract, {}, started)
        print(json.dumps({"case_id": case_id, "case_status": final["case_status"], "next": "create content.json, then rerun with --content", "source_index": str(work / "source_index.json")}, ensure_ascii=False))
        return 0
    supplied = {}
    try:
        content = read_json(args.content)
        if not isinstance(content, dict):
            raise ValueError("content model root must be an object")
        content["case_id"] = case_id
        supplied = content.get("contract_values", {}) if isinstance(content.get("contract_values", {}), dict) else {}
        result["input"]["content_sha256"] = hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        write_json(work / "content.resolved.json", content)
    except Exception as exc:
        result["case_status"] = "blocked"
        result["missing_information"].append({"field": "content", "reason": "content JSON could not be read", "detail": str(exc)})
        result["verification"].append(check("content model parses", False, str(exc)))
        finalize(out / "result.json", result, contract, {}, started)
        print(json.dumps({"case_id": case_id, "case_status": "blocked", "reason": str(exc)}, ensure_ascii=False))
        return 0
    # Remove only named prior runtime artifacts so a failed export cannot reuse stale files.
    prior_artifacts = ["graphical_abstract.svg", "graphical_abstract.pdf", "graphical_abstract.png", "preview_gray.png", "panels.json", "encodings.json", "graph.json", "data_map.json", "layout_report.json", "export_report.json", "evidence.json"]
    for filename in prior_artifacts:
        target = (out / filename).resolve()
        if target.parent == out and target.is_file():
            target.unlink()
    result["panels"] = content.get("panels", [])
    result["uncertainty"] = content.get("uncertainty", [])
    result["change_log"] = list(content.get("change_log", []))
    shape_checks, shape_blocking = validate_content_shape(content)
    blocking = initial_blocking + shape_blocking
    result["verification"].extend(shape_checks)
    for reason in blocking:
        result["missing_information"].append({"field": "content", "reason": reason})
    verified_evidence, evidence_map = verify_evidence(content.get("evidence", []), source_index)
    result["evidence"] = verified_evidence
    evidence_pass = bool(verified_evidence) and all(entry["verification"]["result"] == "pass" for entry in verified_evidence) and len({entry.get("id") for entry in verified_evidence}) == len(verified_evidence)
    result["verification"].append(check("verbatim source quotes, locators, and unique evidence IDs", evidence_pass, [{"id": entry.get("id"), **entry["verification"]} for entry in verified_evidence]))
    derived_map, derived_problems = verify_derived_values(content, evidence_map)
    result["derived_values"] = list(derived_map.values())
    visual_problems, checked_numbers = verify_visual_evidence(content, evidence_map, derived_map)
    result["verification"].append(check("every visual claim/entity/relation/edit has valid evidence", not visual_problems, visual_problems[:100]))
    result["verification"].append(check("displayed numbers match evidence or explicit derivations", not derived_problems and not visual_problems, {"derived_problems": derived_problems, "visual_problems": visual_problems[:100], "numeric_values_checked": checked_numbers}))
    result["case_status"] = "blocked" if blocking else "incomplete"
    svg_path = out / "graphical_abstract.svg"
    preservation = None
    layout = read_json(Path(__file__).parent / "templates" / "layout.json")
    dpi = int(content.get("exports", {}).get("dpi", 300))
    if dpi != 300:
        result["verification"].append(check("required 300 dpi export", False, {"requested_by_content": dpi, "required": 300}))
    else:
        result["verification"].append(check("required 300 dpi export", True, {"dpi": dpi}))
    mode = content.get("mode", "generate")
    font = resolve_font(content_text(content), content.get("font_family"))
    result["font"] = {"family": font.family, "file": font.file, "requested": font.requested, "substituted": font.substituted, "reason": font.reason, "coverage_checked": font.coverage_checked, "missing_glyphs": font.missing_glyphs}
    result["verification"].append(check("font resolved with substitutions recorded", bool(font.family), result["font"]))
    if font.coverage_checked:
        result["verification"].append(check("selected font covers every rendered codepoint", not font.missing_glyphs, {"missing_glyphs": font.missing_glyphs, "family": font.family}))
    else:
        result["verification"].append(not_applicable("font codepoint coverage inspection", "fontTools-compatible font inspection unavailable; visual preview inspection remains required"))
    if not blocking:
        try:
            if mode == "generate":
                encodings, data_map, layout_report = render_graphical_abstract(content, layout, font, source_index, svg_path)
                result["encodings"] = encodings
                result["data_map"] = data_map
                write_json(out / "panels.json", {"case_id": case_id, "panels": content["panels"]})
                write_json(out / "encodings.json", {"case_id": case_id, "encodings": encodings})
                write_json(out / "graph.json", {"case_id": case_id, "mode": mode, "title": content["title"], "panels": content["panels"], "encodings": encodings, "evidence_ids": [entry.get("id") for entry in verified_evidence]})
                write_json(out / "data_map.json", {"case_id": case_id, "marks": data_map, "derived_values": result["derived_values"]})
                write_json(out / "layout_report.json", layout_report)
                if layout_report.get("colors_replaced_for_gray"):
                    result["change_log"].append({"file": svg_path.name, "change": "category colors replaced to meet grayscale separation", "reason": "adjacent category luma difference below 0.12"})
            else:
                changes, preservation = apply_svg_edits(content["edit"]["source_svg"], content["edit"], svg_path)
                result["change_log"].extend(changes)
                result["source_edit"] = preservation
                result["encodings"] = content.get("encodings", [])
                write_json(out / "panels.json", {"case_id": case_id, "panels": content.get("panels", []), "mode": "source_preserving_edit"})
                write_json(out / "encodings.json", {"case_id": case_id, "encodings": result["encodings"]})
                write_json(out / "graph.json", {"case_id": case_id, "mode": mode, "edit": content["edit"], "preservation": preservation})
                write_json(out / "data_map.json", {"case_id": case_id, "marks": [], "edit_operations": content["edit"]["operations"]})
                write_json(out / "layout_report.json", {"mode": "source_preserving_edit", "preservation": preservation, "note": "original geometry retained; inspect rendered edited text"})
            result["artifact"]["editable_source"] = svg_path.name
            brief.update({"status": "artwork rendered", "mode": mode, "content_sha256": result["input"]["content_sha256"], "dpi": dpi})
            write_json(out / "brief.json", brief)
            write_json(out / "evidence.json", {"case_id": case_id, "evidence": verified_evidence, "source_versions": result["source_versions"]})
            finalize(out / "result.json", result, contract, supplied, started)
        except Exception as exc:
            result["verification"].append(check("SVG generation or source-preserving edit", False, {"error": str(exc), "traceback": traceback.format_exc(limit=4)}))
            result["case_status"] = "failed" if mode == "generate" else "blocked"
            result["missing_information"].append({"field": "editable_source", "reason": str(exc)})
            finalize(out / "result.json", result, contract, supplied, started)
            print(json.dumps({"case_id": case_id, "case_status": result["case_status"], "error": str(exc)}, ensure_ascii=False))
            return 0
    canvas_mm = [float(content.get("canvas", {}).get("width_mm", layout["canvas_mm"][0])), float(content.get("canvas", {}).get("height_mm", layout["canvas_mm"][1]))]
    if svg_path.is_file():
        if mode == "edit":
            try:
                canvas_mm = canvas_from_svg(svg_path, content)
            except Exception as exc:
                result["verification"].append(check("source SVG canvas read", False, str(exc)))
        pdf_path, png_path, gray_path, export_report = export_artwork(svg_path, out, dpi, canvas_mm)
        write_json(out / "export_report.json", export_report)
        exports = [path.name for path in (pdf_path, png_path, gray_path) if path.is_file()]
        result["artifact"]["exports"] = exports
        result["artifact"]["preview"] = png_path.name if png_path.is_file() else ""
        result["artifact"]["gray_preview"] = gray_path.name if gray_path.is_file() else ""
        result["artifact"]["files"] = [{"file": path.name, "bytes": path.stat().st_size, "sha256": sha256_file(path)} for path in (svg_path, pdf_path, png_path, gray_path) if path.is_file()]
        result["verification"].extend(verify_exports(export_report, canvas_mm, mode))
        if mode == "generate":
            result["verification"].extend(verify_layout(read_json(out / "layout_report.json"), export_report.get("png", {}), mode))
        else:
            edited_text_checks = verify_edited_text(svg_path, content["edit"].get("operations", []), font)
            result["verification"].extend(edited_text_checks)
            result["uncertainty"].extend({"type": "edited_text_visual_review_required", "detail": entry["detail"]} for entry in edited_text_checks if entry["result"] == "warning")
        result["verification"].extend(verify_svg(svg_path, mode, preservation))
        result["verification"].extend(verify_encodings(result["encodings"], mode))
        expected_marks = sum(len(series.get("points", [])) for panel in content.get("panels", []) if panel.get("chart") for series in panel["chart"].get("series", [])) + sum(1 for panel in content.get("panels", []) if panel.get("scale"))
        svg_ids = {node.attrib["id"] for node in ET.parse(svg_path).getroot().iter() if "id" in node.attrib}
        mapped_ids = [entry.get("mark") for entry in result["data_map"]]
        dangling_marks = [mark for mark in mapped_ids if not mark or mark not in svg_ids]
        result["verification"].append(check("chart and scale elements linked to real SVG IDs and source-data map", len(mapped_ids) == expected_marks and len(mapped_ids) == len(set(mapped_ids)) and not dangling_marks, {"mapped_marks": len(mapped_ids), "expected_chart_and_scale_elements": expected_marks, "missing_svg_ids": dangling_marks}))
        result["export"] = {"backend": export_report.get("chain"), "requested_dpi": dpi, "canvas_mm": canvas_mm, "pdf_backend": export_report.get("pdf_backend"), "png_backend": export_report.get("png_backend")}
    if not result["artifact"]["editable_source"]:
        result["missing_information"].append({"field": "editable_source", "reason": "artwork not rendered; resolve blocking content errors"})
    result["verification"].append(check("single source model drives panels, encodings, artwork and data map", bool(result["input"].get("content_sha256")), {"content_sha256": result["input"].get("content_sha256"), "mode": mode}))
    provisional_failures = failed_checks(result["verification"])
    if not blocking and svg_path.is_file() and not provisional_failures and result["artifact"]["exports"]:
        result["case_status"] = "complete"
    elif result["case_status"] != "blocked":
        result["case_status"] = "incomplete"
    final = finalize(out / "result.json", result, contract, supplied, started)
    print(json.dumps({"case_id": case_id, "case_status": final["case_status"], "result": str(out / "result.json"), "failed_checks": [entry["check"] for entry in failed_checks(final["verification"])]}, ensure_ascii=False))
    return 0


def main():
    parser = argparse.ArgumentParser(description="Source-bound editable graphical abstract workflow")
    parser.add_argument("--case", required=True, help="case.json for exactly one case")
    parser.add_argument("--out", required=True, help="runtime artifact output directory")
    parser.add_argument("--work", help="scratch/extraction directory; default: sibling work directory")
    parser.add_argument("--content", help="Agent-authored source-bound content JSON")
    args = parser.parse_args()
    try:
        return run(args)
    except Exception as exc:
        out = Path(args.out).resolve()
        out.mkdir(parents=True, exist_ok=True)
        result_path = out / "result.json"
        try:
            result = read_json(result_path) if result_path.is_file() else {
                "case_id": "unknown_case",
                "parse": {"status": "failed", "notes": ["unexpected runtime failure before case initialization"]},
                "case_status": "failed",
                "artifact": {"editable_source": "", "exports": [], "preview": "", "gray_preview": ""},
                "evidence": [], "verification": [], "change_log": [], "missing_information": [], "uncertainty": []
            }
            result["case_status"] = "failed"
            result.setdefault("verification", []).append(check("unexpected runtime failure", False, {"error": str(exc), "traceback": traceback.format_exc(limit=6)}))
            result.setdefault("missing_information", []).append({"field": "runtime", "reason": str(exc)})
            write_json(result_path, result)
        except Exception as write_error:
            print(json.dumps({"case_status": "failed", "error": str(exc), "result_write_error": str(write_error)}, ensure_ascii=False))
            return 1
        print(json.dumps({"case_status": "failed", "error": str(exc), "result": str(result_path)}, ensure_ascii=False))
        return 0


if __name__ == "__main__":
    sys.exit(main())
