from pathlib import Path
import xml.etree.ElementTree as ET

from .svg import ROLES, luma


def check(name, passed, detail=""):
    return {"check": name, "result": "pass" if passed else "fail", "detail": detail}


def not_applicable(name, detail):
    return {"check": name, "result": "not_applicable", "detail": detail}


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
            for item in panel.get("items", []):
                if not item.get("id") or not str(item.get("label", "")).strip():
                    blocking.append(f"panel {role}: item id/label missing")
                for coordinate in ("x", "y"):
                    if coordinate in item and not 0 <= float(item[coordinate]) <= 1:
                        blocking.append(f"item {item.get('id')}: {coordinate} outside normalized bounds")
            chart = panel.get("chart")
            if chart:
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
                        if not isinstance(point.get("y"), (int, float)):
                            blocking.append(f"series {entry.get('name')}: nonnumeric y value")
                        if point.get("error") is not None and (not isinstance(point["error"], (int, float)) or point["error"] < 0):
                            blocking.append(f"series {entry.get('name')}: invalid error value")
        evidence_count = len(content.get("evidence", []))
        checks.append(check("minimum structured evidence count", evidence_count >= 5, {"count": evidence_count, "minimum": 5}))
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
