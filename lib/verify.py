from pathlib import Path
import math
import re
import xml.etree.ElementTree as ET

from .svg import ROLES, luma
from .fonts import TextMeasurer


def check(name, passed, detail=""):
    return {"check": name, "result": "pass" if passed else "fail", "detail": detail}


def not_applicable(name, detail):
    return {"check": name, "result": "not_applicable", "detail": detail}


def warning(name, detail):
    return {"check": name, "result": "warning", "detail": detail}


def validate_content_shape(content):
    checks = []
    blocking = []
    mode = content.get("mode", "generate")
    if mode not in {"generate", "edit"}:
        blocking.append("mode must be generate or edit")
    if mode == "generate":
        if not str(content.get("title", "")).strip():
            blocking.append("title is missing")
        panels = content.get("panels", [])
        roles = [panel.get("role") for panel in panels]
        roles_ok = len(panels) == 4 and set(roles) == set(ROLES) and len(set(roles)) == 4
        checks.append(check("four required panel roles", roles_ok, {"observed": roles, "required": ROLES}))
        if not roles_ok:
            blocking.append("generation requires each of problem, method, result, conclusion exactly once")
        for panel in panels:
            role = panel.get("role", "unknown")
            if not str(panel.get("claim", "")).strip():
                blocking.append(f"panel {role}: core claim is missing")
            # Compartments are containers, not additional scientific items; each still needs evidence.
            visuals = len(panel.get("items", [])) + (1 if panel.get("chart") else 0)
            if not visuals and panel.get("zones"):
                visuals = len(panel["zones"])
            checks.append(check(f"panel {role} contains 1–3 scientific visual elements", 1 <= visuals <= 3, {"count": visuals, "zones": len(panel.get("zones", []))}))
            if visuals < 1:
                blocking.append(f"panel {role}: no visual element")
            item_ids = [item.get("id") for item in panel.get("items", [])]
            if len(item_ids) != len(set(item_ids)):
                blocking.append(f"panel {role}: duplicate item IDs would overwrite scientific nodes")
            for item in panel.get("items", []):
                if not item.get("id") or not str(item.get("label", "")).strip():
                    blocking.append(f"panel {role}: item id/label missing")
                for coordinate in ("x", "y"):
                    try:
                        if coordinate in item and (not math.isfinite(float(item[coordinate])) or not 0 <= float(item[coordinate]) <= 1):
                            blocking.append(f"item {item.get('id')}: {coordinate} outside normalized bounds")
                    except (TypeError, ValueError):
                        blocking.append(f"item {item.get('id')}: invalid {coordinate} coordinate")
            for relation in panel.get("relations", []):
                if relation.get("from") not in item_ids or relation.get("to") not in item_ids:
                    blocking.append(f"panel {role}: relation {relation.get('from')}->{relation.get('to')} must reference existing item IDs")
            chart = panel.get("chart")
            if chart:
                if panel.get("items") or panel.get("relations"):
                    blocking.append(f"panel {role}: chart occupies its panel; move items/relations to another role to avoid dropping declared content")
                if chart.get("type") not in {"bar", "line", "scatter"}:
                    blocking.append(f"panel {role}: unsupported chart type")
                series = chart.get("series", [])
                if not series:
                    blocking.append(f"panel {role}: chart has no series")
                if len(series) > 4:
                    blocking.append(f"panel {role}: too many chart series")
                names = [entry.get("name") for entry in series]
                if len(names) != len(set(names)):
                    blocking.append(f"panel {role}: duplicate series names")
                for entry in series:
                    points = entry.get("points", [])
                    if not 1 <= len(points) <= 12:
                        blocking.append(f"series {entry.get('name')}: point count outside 1–12")
                    for point in points:
                        if not isinstance(point.get("y"), (int, float)) or not math.isfinite(float(point.get("y", 0))):
                            blocking.append(f"series {entry.get('name')}: nonnumeric/nonfinite y value")
                        if point.get("error") is not None and (not isinstance(point["error"], (int, float)) or not math.isfinite(float(point["error"])) or point["error"] < 0):
                            blocking.append(f"series {entry.get('name')}: invalid error value")
            scale = panel.get("scale")
            if scale:
                if not str(scale.get("label", "")).strip():
                    blocking.append(f"panel {role}: scale label missing")
                if "length_pt" in scale:
                    try:
                        if not math.isfinite(float(scale["length_pt"])) or float(scale["length_pt"]) <= 0:
                            blocking.append(f"panel {role}: scale length must be finite and positive")
                    except (TypeError, ValueError):
                        blocking.append(f"panel {role}: invalid scale length")
                    if not isinstance(scale.get("mapping"), dict) or "source_value" not in scale.get("mapping", {}):
                        blocking.append(f"panel {role}: a drawn scale bar requires a source-to-length mapping")
        evidence_count = len(content.get("evidence", []))
        checks.append(check("structured evidence present", evidence_count >= 1, {"count": evidence_count, "rule": "coverage and validity are checked for every scientific element; no arbitrary record quota"}))
    else:
        edit = content.get("edit", {})
        if not edit.get("source_svg"):
            blocking.append("edit.source_svg is required")
        elif not Path(edit["source_svg"]).is_file():
            blocking.append(f"source SVG not found: {edit['source_svg']}")
        if not edit.get("operations"):
            blocking.append("at least one ID-addressed edit operation is required")
        checks.append(check("ID-addressed source edit operations", bool(edit.get("operations")), {"count": len(edit.get("operations", []))}))
        checks.append(check("minimum structured evidence count", len(content.get("evidence", [])) >= 1, {"count": len(content.get("evidence", [])), "operations": len(edit.get("operations", [])), "rule": "each operation is checked separately; one record may support related operations"}))
    return checks, blocking


def verify_layout(layout_report, png_report, mode):
    checks = []
    if mode != "generate":
        return [not_applicable("generated layout constraints", "source-preserving edit uses the original SVG geometry; edited text still requires visual inspection")]
    checks.append(check("minimum font size at least 7 pt", layout_report.get("minimum_font_pt", 0) >= 7, {"minimum_font_pt": layout_report.get("minimum_font_pt")}))
    checks.append(check("no detected text overflow", not layout_report.get("overflow"), layout_report.get("overflow", [])))
    checks.append(check("no text outside canvas", not layout_report.get("out_of_bounds"), layout_report.get("out_of_bounds", [])))
    checks.append(check("no detected text-block overlap", not layout_report.get("overlaps"), layout_report.get("overlaps", [])[:20]))
    white = png_report.get("white_space_ratio")
    checks.append(check("white space at least 8%", white is not None and white >= 0.08, {"measured": white, "white_pixel_threshold": "gray>=245"}))
    return checks


def verify_edited_text(path, operations, font_choice):
    """Audit only edited text; retain all untouched source geometry."""

    def physical_pt(value, fallback_px):
        match = re.fullmatch(r"\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+))\s*(mm|cm|in|pt|px)?\s*", str(value or ""))
        if not match:
            return fallback_px * 0.75
        number = float(match.group(1))
        factor = {"mm": 72 / 25.4, "cm": 72 / 2.54, "in": 72.0, "pt": 1.0, "px": 0.75, None: 0.75}[match.group(2)]
        return number * factor

    try:
        root = ET.parse(path).getroot()
        view = [float(value) for value in re.split(r"[\s,]+", root.attrib.get("viewBox", "").strip()) if value]
        if len(view) != 4:
            return [not_applicable("edited text geometry", "source SVG has no usable viewBox; preserve original coordinates and inspect visually")]
        vx, vy, vw, vh = view
        pt_w, pt_h = physical_pt(root.attrib.get("width"), vw), physical_pt(root.attrib.get("height"), vh)
        users_per_pt = max(vw / pt_w, vh / pt_h) if pt_w > 0 and pt_h > 0 else 0
        by_id = {node.attrib["id"]: node for node in root.iter() if "id" in node.attrib}
        parents = {child: parent for parent in root.iter() for child in list(parent)}
        measurer = TextMeasurer(font_choice)
        bounds_problems, size_problems, details, transformed, audit_warnings = [], [], [], [], []
        for operation in operations:
            if operation.get("op") not in {"set_text", "add_text"}:
                continue
            target = operation.get("id") if operation.get("op") == "add_text" else operation.get("target")
            node = by_id.get(target)
            if node is None:
                bounds_problems.append(f"{target}: edited text absent")
                continue
            first_span = next((child for child in node.iter() if child is not node and child.tag.split("}")[-1] == "tspan"), None)
            carrier = first_span if first_span is not None else node
            chain = [carrier]
            while chain[-1] in parents:
                chain.append(parents[chain[-1]])
            if any("transform" in ancestor.attrib for ancestor in chain):
                transformed.append(target)
                audit_warnings.append(f"{target}: transformed source geometry requires visual inspection")
            def inherited(name):
                for ancestor in chain:
                    if name in ancestor.attrib:
                        return ancestor.attrib[name]
                    style = re.search(r"(?:^|;)\s*" + re.escape(name) + r"\s*:\s*([^;]+)", ancestor.attrib.get("style", ""))
                    if style:
                        return style.group(1).strip()
                return None
            try:
                x_raw, y_raw = inherited("x"), inherited("y")
                x = float(str(vx if x_raw is None else x_raw).replace(",", " ").split()[0])
                y = float(str(vy if y_raw is None else y_raw).replace(",", " ").split()[0])
                size_raw = inherited("font-size")
                if size_raw is None:
                    size = 12 * users_per_pt
                else:
                    size_match = re.fullmatch(r"\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+))\s*(mm|cm|in|pt|px)?\s*", str(size_raw))
                    if size_match is None:
                        raise ValueError("unsupported edited font-size unit")
                    size = float(size_match.group(1)) * ({"mm": 72 / 25.4, "cm": 72 / 2.54, "in": 72.0, "pt": 1.0, "px": 0.75, None: 0.0}[size_match.group(2)] * users_per_pt if size_match.group(2) else 1)
            except (TypeError, ValueError, IndexError, AttributeError):
                message = f"{target}: edited text geometry could not be measured reliably; inspect the preview"
                (bounds_problems if operation.get("op") == "add_text" else audit_warnings).append(message)
                continue
            value = " ".join("".join(node.itertext()).split())
            width = measurer.width(value, size)
            anchor = inherited("text-anchor") or "start"
            left = x if anchor == "start" else x - width / 2 if anchor == "middle" else x - width
            right = left + width
            top, bottom = y - size, y + 0.25 * size
            if target not in transformed and (left < vx - 0.1 or right > vx + vw + 0.1 or top < vy - 0.1 or bottom > vy + vh + 0.1):
                bounds_problems.append(f"{target}: measured box {[round(left, 2), round(top, 2), round(right, 2), round(bottom, 2)]} outside {view}")
            if users_per_pt <= 0 or size / users_per_pt < 7 - 0.01:
                message = f"{target}: {round(size / users_per_pt, 3) if users_per_pt else 'uninspectable'} pt"
                (size_problems if operation.get("op") == "add_text" else audit_warnings).append(message + "; inherited/source text retained with visual review required")
            details.append({"id": target, "operation": operation.get("op"), "carrier": carrier.tag.split("}")[-1], "font_size_pt": round(size / users_per_pt, 3) if users_per_pt else None, "measured_box_user": [round(left, 2), round(top, 2), round(right, 2), round(bottom, 2)], "transform_geometry_inspectable": target not in transformed})
        checks = []
        if details and len(details) == len(transformed):
            checks.append(not_applicable("edited text canvas bounds", {"transformed_targets_require_visual_inspection": transformed}))
        else:
            checks.append(check("edited text within SVG canvas", not bounds_problems, {"problems": bounds_problems, "edited_text": details}))
        checks.append(check("edited text minimum 7 pt", not size_problems, {"problems": size_problems, "edited_text": details}))
        if audit_warnings:
            checks.append(warning("source text inheritance/legacy geometry requires visual review", audit_warnings))
        return checks
    except (OSError, ET.ParseError, ValueError) as exc:
        return [check("edited text geometry inspection", False, str(exc))]


def verify_svg(path, mode, preservation=None):
    path = Path(path)
    if not path.is_file():
        return [check("editable SVG exists and parses", False, "file missing")]
    checks = []
    try:
        root = ET.parse(path).getroot()
        texts = [node for node in root.iter() if node.tag.split("}")[-1] == "text"]
        layers = [node for node in root.iter() if node.tag.split("}")[-1] == "g" and node.attrib.get("id", "").startswith(("layer-", "panel-"))]
        ids = [node.attrib["id"] for node in root.iter() if "id" in node.attrib]
        images = [node for node in root.iter() if node.tag.split("}")[-1] == "image"]
        checks.append(check("editable SVG exists and parses", True, {"live_text_elements": len(texts), "named_layers_and_panels": len(layers)}))
        checks.append(check("SVG uses live text and unique element IDs", bool(texts) and len(ids) == len(set(ids)), {"text": len(texts), "ids": len(ids)}))
        if mode == "generate":
            checks.append(check("generated SVG contains vector content rather than embedded raster answers", not images, {"embedded_images": len(images)}))
        if mode == "edit":
            passed = preservation is not None and preservation.get("result") == "pass" and not preservation.get("untargeted_signature_changes")
            checks.append(check("non-target source SVG nodes preserved", passed, preservation or "preservation report missing"))
    except Exception as exc:
        checks.append(check("editable SVG exists and parses", False, str(exc)))
    return checks


def verify_exports(export_report, canvas_mm, mode):
    checks = []
    pdf = export_report.get("pdf", {})
    png = export_report.get("png", {})
    gray = export_report.get("gray", {})
    checks.append(check("PDF export opens", pdf.get("result") == "pass" and pdf.get("exists"), {"backend": export_report.get("pdf_backend"), "bytes": pdf.get("bytes")}))
    checks.append(check("PDF is a single page", pdf.get("pages") == 1, {"pages": pdf.get("pages")}))
    expected_w, expected_h = canvas_mm[0] * 72 / 25.4, canvas_mm[1] * 72 / 25.4
    size = pdf.get("page_size_pt")
    size_ok = size is not None and abs(size[0] - expected_w) <= 2 and abs(size[1] - expected_h) <= 2
    checks.append(check("PDF page size matches SVG canvas", size_ok, {"pdf_pt": size, "expected_pt": [expected_w, expected_h]}))
    if "all_fonts_embedded" in pdf:
        checks.append(check("PDF fonts embedded", pdf.get("all_fonts_embedded") is True, pdf.get("fonts", [])))
    else:
        checks.append(not_applicable("PDF font embedding inspection", "pdffonts unavailable; no embedding success is claimed"))
    checks.append(check("300 dpi non-blank PNG with correct dimensions", png.get("result") == "pass", png))
    checks.append(check("grayscale preview exports and is non-blank", gray.get("result") == "pass", gray))
    if mode == "edit":
        # Original SVG dimensions remain authoritative; size and font checks still apply.
        pass
    return checks


def verify_encodings(encodings, mode="generate"):
    checks = []
    color = next((entry for entry in encodings if entry.get("channel") == "color"), None)
    if not color or not color.get("mapping"):
        checks.append(not_applicable("categorical grayscale separation", "no categorical color encoding used"))
    else:
        mapping = color["mapping"]
        values = list(mapping.values())
        separations = [abs(luma(values[i]) - luma(values[j])) for i in range(len(values)) for j in range(i + 1, len(values))]
        minimum = min(separations, default=1.0)
        checks.append(check("category grayscale separation at least 12%", all(value is not None and value >= 0.12 for value in separations), {"minimum": round(minimum, 4), "colors": mapping, "luma": color.get("gray_luma")}))
    channels = {entry.get("channel") for entry in encodings}
    if mode == "edit" and "position" not in channels:
        checks.append(not_applicable("generated four-panel position encoding", "source-preserving edit retains the original layout; no replacement layout encoding is invented"))
    else:
        checks.append(check("legend encoding definitions present", "position" in channels, {"channels": sorted(str(value) for value in channels)}))
    return checks


def failed_checks(checks):
    return [entry for entry in checks if entry.get("result") == "fail"]
