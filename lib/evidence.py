import json
import math
import re
import unicodedata

NUMBER_RE = re.compile(r"(?<![A-Za-z])[-+−–]?(?:\d+(?:,\d{3})+|\d*\.\d+|\d+)(?:[eE][-+]?\d+)?")


def normalized(text):
    text = unicodedata.normalize("NFKC", str(text or ""))
    return re.sub(r"\s+", " ", text).strip()


def numeric_tokens(text):
    tokens = []
    for match in NUMBER_RE.finditer(str(text)):
        token = match.group(0).replace("−", "-").replace("–", "-")
        tokens.append(token)
    return tokens


def number_in_text(token, text):
    # Compare complete numeric tokens: a displayed 5 must not be supported by 50.
    try:
        target = float(str(token).replace(",", "").replace("−", "-").replace("–", "-"))
    except ValueError:
        return False
    for candidate in numeric_tokens(str(text)):
        try:
            if math.isclose(float(candidate.replace(",", "")), target, rel_tol=0, abs_tol=1e-12):
                return True
        except ValueError:
            pass
    return False


def source_text_for(entry):
    if not entry.get("extract"):
        return ""
    try:
        with open(entry["extract"], encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        return ""


def page_slice(text, page):
    marker = re.compile(r"^=== PAGE (\d+) ===$", re.MULTILINE)
    matches = list(marker.finditer(text))
    for index, match in enumerate(matches):
        if int(match.group(1)) == int(page):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
            return text[match.end():end]
    return ""


def find_source(reference, index):
    ref = str(reference or "")
    for entry in index:
        if ref in {entry.get("source_id"), entry.get("name"), entry.get("path")}:
            return entry
    return None


def structured_locator_slice(item, source, text, problems):
    suffix = source.get("suffix", "")
    search_text = text
    if item.get("row") is not None and suffix in {".xlsx", ".xlsm"}:
        row_pattern = re.compile(r"^Row " + re.escape(str(item["row"])) + r"(?:\t|$)", re.MULTILINE)
        match = row_pattern.search(text)
        if match:
            end = text.find("\n", match.start())
            search_text = text[match.start():end if end >= 0 else len(text)]
        else:
            problems.append("workbook row not found")
            return ""
    if item.get("cell"):
        cell = re.escape(str(item["cell"]).upper())
        match = re.search(r"(?:^|\t)" + cell + r"=([^\t\n]*)", text)
        if not match:
            problems.append("workbook cell not found")
            return ""
        search_text = match.group(1)
    if item.get("column") and suffix in {".csv", ".tsv"}:
        delimiter = "\t" if suffix == ".tsv" else ","
        lines = [line for line in text.splitlines() if line.strip()]
        headers = lines[0].split(delimiter) if lines else []
        column = str(item["column"])
        if column not in headers:
            problems.append("table column absent from header")
            return ""
        row_index = item.get("row", 2)
        if not isinstance(row_index, int) or row_index < 2 or row_index > len(lines):
            problems.append("data row outside table")
            return ""
        search_text = lines[row_index - 1].split(delimiter)[headers.index(column)]
    elif item.get("column") and suffix in {".xlsx", ".xlsm"} and re.fullmatch(r"[A-Za-z]+", str(item["column"])):
        column = str(item["column"]).upper()
        matches = re.findall(r"(?:^|\t)" + re.escape(column) + r"\d+=[^\t\n]*", search_text)
        if not matches:
            problems.append("workbook column has no cited cells")
            return ""
        search_text = "\n".join(matches)
    if item.get("field") and suffix == ".json":
        try:
            with open(source["path"], encoding="utf-8-sig") as handle:
                data = json.load(handle)
            field = str(item["field"])
            tokens = re.findall(r"\[[0-9]+\]|[^.\[\]]+", field.removeprefix("$").lstrip("."))
            if tokens:
                current = data
                for token in tokens:
                    if token.startswith("["):
                        current = current[int(token[1:-1])]
                    else:
                        current = current[token]
            else:
                def locate(value):
                    if isinstance(value, dict):
                        if field in value:
                            return value[field]
                        for child in value.values():
                            found = locate(child)
                            if found is not None:
                                return found
                    return None
                current = locate(data)
            if current is None:
                problems.append("JSON field not found")
                return ""
            search_text = current if isinstance(current, str) else json.dumps(current, ensure_ascii=False)
        except (KeyError, IndexError, TypeError, ValueError, OSError, json.JSONDecodeError) as exc:
            problems.append("JSON field not found: " + str(exc)[:120])
            return ""
    for key in ("section", "figure"):
        if item.get(key):
            marker = re.search(re.escape(str(item[key])), text, re.IGNORECASE)
            if not marker:
                problems.append(f"{key} locator label not found")
                return ""
            search_text = text[marker.start():marker.start() + 5000]
    return search_text


def verify_evidence(evidence, source_index):
    verified = []
    evidence_map = {}
    for item in evidence:
        record = dict(item)
        problems = []
        source = find_source(item.get("source"), source_index)
        if source is None:
            problems.append("unknown source reference")
            text = ""
        else:
            record["source_id"] = source["source_id"]
            record["source_sha256"] = source["sha256"]
            text = source_text_for(source)
            if not text:
                problems.append("source has no searchable extraction")
        quote = str(item.get("quote", ""))
        search_text = text
        if item.get("page") is not None:
            search_text = page_slice(text, item["page"])
            if not search_text:
                problems.append("cited page has no extracted text")
        if (item.get("row") is not None or item.get("line") is not None) and (not source or source.get("suffix") not in {".csv", ".tsv", ".xlsx", ".xlsm"}):
            row_number = item.get("row", item.get("line"))
            lines = search_text.splitlines()
            if not isinstance(row_number, int) or row_number < 1 or row_number > len(lines):
                problems.append("row/line outside extracted source")
                search_text = ""
            else:
                search_text = lines[row_number - 1]
        if source is not None:
            search_text = structured_locator_slice(item, source, search_text, problems)
        match_mode = None
        if quote and quote in search_text:
            match_mode = "exact"
        elif quote and normalized(quote) in normalized(search_text) and normalized(quote):
            match_mode = "whitespace_normalized"
        else:
            problems.append("quote does not occur at cited locator")
        if not any(key in item for key in ("page", "row", "line", "field", "column", "cell", "section", "figure")):
            problems.append("no source locator supplied")
        if not str(item.get("claim", "")).strip():
            problems.append("empty claim")
        record["verification"] = {"result": "pass" if not problems else "fail", "match": match_mode, "problems": problems}
        verified.append(record)
        if item.get("id"):
            if item["id"] in evidence_map:
                record["verification"]["result"] = "fail"
                record["verification"]["problems"].append("duplicate evidence id")
            evidence_map[item["id"]] = record
    return verified, evidence_map


def valid_quote_text(ids, evidence_map):
    chunks = []
    for evidence_id in ids:
        record = evidence_map.get(evidence_id, {})
        if record.get("verification", {}).get("result") == "pass":
            chunks.append(str(record.get("quote", "")))
    return "\n".join(chunks)


def reference_check(ids, location, evidence_map, problems):
    if not ids:
        problems.append(f"{location}: no evidence_ids")
        return
    for evidence_id in ids:
        record = evidence_map.get(evidence_id)
        if record is None:
            problems.append(f"{location}: unknown evidence id {evidence_id}")
        elif record.get("verification", {}).get("result") != "pass":
            problems.append(f"{location}: evidence {evidence_id} failed source verification")


def numeric_check(text, ids, location, evidence_map, problems, derived_ok=False):
    if text is None or derived_ok:
        return
    quote_text = valid_quote_text(ids, evidence_map)
    for token in numeric_tokens(str(text)):
        if not number_in_text(token, quote_text):
            problems.append(f"{location}: number {token!r} absent from linked evidence quotes")


def verify_derived_values(content, evidence_map):
    records = {}
    problems = []
    for derived in content.get("derived_values", []):
        derived_id = derived.get("id")
        location = f"derived {derived_id}"
        reference_check(derived.get("evidence_ids", []), location, evidence_map, problems)
        operands = derived.get("operands", [])
        operation = derived.get("operation")
        expected = None
        try:
            if operation == "difference" and len(operands) == 2:
                expected = operands[0] - operands[1]
            elif operation in {"ratio", "fold_change"} and len(operands) == 2:
                expected = operands[0] / operands[1]
            elif operation == "percent_change" and len(operands) == 2:
                expected = (operands[0] - operands[1]) / abs(operands[1]) * 100
            elif operation == "mean" and operands:
                expected = sum(operands) / len(operands)
            elif operation == "sum" and operands:
                expected = sum(operands)
            else:
                problems.append(f"{location}: unsupported operation/operand count")
        except (ZeroDivisionError, TypeError):
            problems.append(f"{location}: invalid arithmetic")
        if expected is not None:
            digits = derived.get("rounding_digits")
            compared = round(expected, digits) if isinstance(digits, int) else expected
            if not math.isclose(float(derived.get("value", float("nan"))), compared, rel_tol=1e-9, abs_tol=1e-9):
                problems.append(f"{location}: reported value does not match {operation}")
            quote_text = valid_quote_text(derived.get("evidence_ids", []), evidence_map)
            for operand in operands:
                if not number_in_text(str(operand), quote_text):
                    problems.append(f"{location}: operand {operand} absent from evidence quotes")
        record = dict(derived)
        record["verification"] = {"result": "pass" if not any(p.startswith(location + ":") for p in problems) else "fail", "computed": expected}
        if derived_id:
            if derived_id in records:
                problems.append(f"{location}: duplicate derived id")
            records[derived_id] = record
    return records, problems


def verify_visual_evidence(content, evidence_map, derived_map):
    problems = []
    checked_numbers = 0

    def check_numbers(text, ids, location, derived_id=None):
        nonlocal checked_numbers
        if derived_id:
            derived = derived_map.get(derived_id)
            if not derived:
                problems.append(f"{location}: unknown derived id {derived_id}")
            elif derived.get("verification", {}).get("result") != "pass":
                problems.append(f"{location}: derived id {derived_id} did not validate")
            else:
                tokens = numeric_tokens(str(text))
                if len(tokens) != 1 or not math.isclose(float(tokens[0].replace(",", "")), float(derived["value"]), rel_tol=1e-9, abs_tol=1e-9):
                    problems.append(f"{location}: displayed value does not match derived id {derived_id}")
            return True
        before = len(problems)
        numeric_check(text, ids, location, evidence_map, problems)
        checked_numbers += len(numeric_tokens(str(text))) if text is not None else 0
        return len(problems) == before

    def check_mapping(mapping, target_value, ids, location):
        if not isinstance(mapping, dict) or "source_value" not in mapping:
            problems.append(f"{location}: source-to-display mapping missing")
            return
        source_value = mapping.get("source_value")
        check_numbers(source_value, ids, location + " source value")
        try:
            expected = float(source_value) * float(mapping.get("scale", 1)) + float(mapping.get("offset", 0))
            if not math.isclose(float(target_value), expected, rel_tol=1e-9, abs_tol=1e-9):
                problems.append(f"{location}: display geometry does not match declared mapping")
        except (TypeError, ValueError):
            problems.append(f"{location}: invalid numeric geometry mapping")

    all_panel_ids = []
    for panel in content.get("panels", []):
        for evidence_id in panel.get("evidence_ids", []):
            if evidence_id not in all_panel_ids:
                all_panel_ids.append(evidence_id)
    for field in ("title", "subtitle"):
        ids = content.get(field + "_evidence_ids") or all_panel_ids
        if content.get(field + "_evidence_ids"):
            reference_check(ids, field, evidence_map, problems)
        check_numbers(content.get(field), ids, field)

    for panel in content.get("panels", []):
        role = panel.get("role", "unknown")
        panel_ids = panel.get("evidence_ids", [])
        reference_check(panel_ids, f"panel {role}", evidence_map, problems)
        check_numbers(panel.get("claim"), panel_ids, f"panel {role} claim")
        for item in panel.get("items", []):
            location = f"item {item.get('id', role)}"
            ids = item.get("evidence_ids", [])
            reference_check(ids, location, evidence_map, problems)
            check_numbers(item.get("label"), ids, location + " label")
            check_numbers(item.get("value"), ids, location + " value", item.get("derived_id"))
            check_numbers(item.get("unit"), ids, location + " unit")
        for relation in panel.get("relations", []):
            location = f"relation {role}:{relation.get('from')}->{relation.get('to')}"
            reference_check(relation.get("evidence_ids", []), location, evidence_map, problems)
            check_numbers(relation.get("label"), relation.get("evidence_ids", []), location + " label")
        for zone in panel.get("zones", []):
            zone_ids = zone.get("evidence_ids", [])
            reference_check(zone_ids, f"zone {zone.get('id')}", evidence_map, problems)
            check_numbers(zone.get("label"), zone_ids, f"zone {zone.get('id')} label")
        if panel.get("scale"):
            scale = panel["scale"]
            reference_check(scale.get("evidence_ids", []), f"scale {role}", evidence_map, problems)
            check_numbers(scale.get("label"), scale.get("evidence_ids", []), f"scale {role}")
            if "length_pt" in scale:
                mapping = scale.get("mapping", {})
                check_mapping(mapping, scale.get("length_pt"), scale.get("evidence_ids", []), f"scale {role} length")
                try:
                    source_value = float(mapping.get("source_value"))
                    multiplier = float(mapping.get("scale", 1))
                    offset = float(mapping.get("offset", 0))
                    label_values = [float(token.replace(",", "")) for token in numeric_tokens(scale.get("label", ""))]
                    if not math.isfinite(source_value) or source_value <= 0 or not math.isfinite(multiplier) or multiplier <= 0 or not math.isclose(offset, 0, abs_tol=1e-9):
                        problems.append(f"scale {role}: source value and scale must be finite/positive with zero offset")
                    if not any(math.isclose(source_value, token, rel_tol=1e-9, abs_tol=1e-9) for token in label_values):
                        problems.append(f"scale {role}: source_value does not match a numeric token in the scale label")
                except (TypeError, ValueError):
                    problems.append(f"scale {role}: invalid source value, multiplier, or label")
        chart = panel.get("chart")
        if chart:
            chart_ids = list(panel_ids)
            for series in chart.get("series", []):
                for evidence_id in series.get("evidence_ids", []) + [eid for point in series.get("points", []) for eid in point.get("evidence_ids", [])]:
                    if evidence_id not in chart_ids:
                        chart_ids.append(evidence_id)
            for label_key in ("x_label", "y_label", "unit"):
                check_numbers(chart.get(label_key), chart_ids, f"chart {role} {label_key}")
            for series in chart.get("series", []):
                series_ids = series.get("evidence_ids", [])
                reference_check(series_ids, f"series {series.get('name')}", evidence_map, problems)
                series_label_ids = series_ids + [eid for point in series.get("points", []) for eid in point.get("evidence_ids", []) if eid not in series_ids]
                check_numbers(series.get("name"), series_label_ids, f"series {series.get('name')} name")
                for index, point in enumerate(series.get("points", []), 1):
                    location = f"chart {series.get('name')} point {index}"
                    ids = point.get("evidence_ids") or series_ids
                    reference_check(ids, location, evidence_map, problems)
                    check_numbers(point.get("y"), ids, location + " y", point.get("derived_id"))
                    check_numbers(point.get("error"), ids, location + " error")
                    if isinstance(point.get("x"), (int, float)) or numeric_tokens(str(point.get("x", ""))):
                        check_numbers(point.get("x"), ids, location + " x")
    for operation in content.get("edit", {}).get("operations", []):
        location = f"edit {operation.get('op')} {operation.get('target')}"
        ids = operation.get("evidence_ids", [])
        reference_check(ids, location, evidence_map, problems)
        if operation.get("op") in {"set_text", "add_text"}:
            check_numbers(operation.get("value"), ids, location + " text")
        elif operation.get("op") == "set_attribute":
            mapping = operation.get("mapping")
            if isinstance(mapping, dict) and "source_value" in mapping:
                check_mapping(mapping, operation.get("value"), ids, location + " attribute")
            else:
                raw_value = str(operation.get("value", "")).strip()
                numeric_attribute = re.fullmatch(r"[-+−–]?(?:\d+(?:,\d{3})+|\d*\.\d+|\d+)(?:[eE][-+]?\d+)?(?:\s*(?:pt|px|mm|cm|in|deg|%))?", raw_value)
                if numeric_attribute:
                    check_numbers(operation.get("value"), ids, location + " attribute value")
                elif operation.get("name") in {"d", "points", "transform", "viewBox"} and numeric_tokens(raw_value):
                    problems.append(f"{location}: complex numeric attribute requires an explicit supported mapping")
    return problems, checked_numbers
