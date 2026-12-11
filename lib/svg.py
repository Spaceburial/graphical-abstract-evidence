import colorsys
import copy
import hashlib
import html
import json
import math
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from .fonts import TextMeasurer

MM_TO_PT = 72.0 / 25.4
ROLES = ["problem", "method", "result", "conclusion"]


def esc(value):
    return html.escape(str(value if value is not None else ""), quote=True)


def slug(value):
    text = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(value)).strip("-")
    return text or "item"


def hex_rgb(value):
    match = re.fullmatch(r"#([0-9A-Fa-f]{6})", str(value or ""))
    if not match:
        return None
    raw = match.group(1)
    return tuple(int(raw[i:i + 2], 16) for i in (0, 2, 4))


def rgb_hex(rgb):
    return "#" + "".join(f"{max(0, min(255, round(channel))):02X}" for channel in rgb)


def luma(value):
    rgb = hex_rgb(value)
    if rgb is None:
        return None
    return (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255.0


def targeted_color(hue, saturation, target):
    low, high = 0.05, 0.95
    for _ in range(28):
        lightness = (low + high) / 2
        rgb = colorsys.hls_to_rgb(hue / 360.0, lightness, saturation)
        value = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
        if value < target:
            low = lightness
        else:
            high = lightness
    return rgb_hex(tuple(channel * 255 for channel in rgb))


def safe_palette(count):
    target_sets = {
        1: [0.32],
        2: [0.16, 0.62],
        3: [0.10, 0.39, 0.70],
        4: [0.08, 0.25, 0.47, 0.72],
        5: [0.07, 0.22, 0.38, 0.55, 0.74],
        6: [0.07, 0.20, 0.34, 0.48, 0.63, 0.79],
    }
    targets = target_sets.get(count, [0.07 + i * 0.72 / max(1, count - 1) for i in range(count)])
    hues = [215, 32, 168, 275, 120, 0, 190, 55]
    saturations = [0.62, 0.78, 0.52, 0.46, 0.52, 0.58, 0.55, 0.70]
    return [targeted_color(hues[i % len(hues)], saturations[i % len(saturations)], target) for i, target in enumerate(targets)]


def build_encodings(content):
    encodings = copy.deepcopy(content.get("encodings", []))
    categories = []
    for panel in content.get("panels", []):
        for item in panel.get("items", []):
            if item.get("group") and item["group"] not in categories:
                categories.append(item["group"])
        chart = panel.get("chart") or {}
        for series in chart.get("series", []):
            if series.get("name") and series["name"] not in categories:
                categories.append(series["name"])
    color = next((entry for entry in encodings if entry.get("channel") == "color"), None)
    if color is None and categories:
        color = {"channel": "color", "field": "series_or_group", "legend": "Category"}
        encodings.append(color)
    replaced = False
    mapping = {}
    if color is not None:
        requested = color.get("mapping", {}) if isinstance(color.get("mapping", {}), dict) else {}
        defaults = safe_palette(max(1, len(categories)))
        for index, category in enumerate(categories):
            candidate = requested.get(category)
            mapping[category] = candidate if hex_rgb(candidate) else defaults[index % len(defaults)]
        if any(mapping[a] == mapping[b] or abs(luma(mapping[a]) - luma(mapping[b])) < 0.12 for i, a in enumerate(categories) for b in categories[i + 1:]):
            mapping = dict(zip(categories, safe_palette(len(categories))))
            replaced = True
        elif any(mapping[category] != requested.get(category) for category in requested if category in mapping):
            replaced = True
        color["mapping"] = mapping
        color["gray_luma"] = {category: round(luma(value), 4) for category, value in mapping.items()}
        color["gray_minimum_separation"] = round(min((abs(luma(mapping[a]) - luma(mapping[b])) for i, a in enumerate(categories) for b in categories[i + 1:]), default=1.0), 4)
    relation_kinds = []
    chart_units = []
    for panel in content.get("panels", []):
        for relation in panel.get("relations", []):
            if relation.get("kind") not in relation_kinds:
                relation_kinds.append(relation.get("kind"))
        if panel.get("layout") == "flow":
            if "sequence" not in relation_kinds:
                relation_kinds.append("sequence")
        chart = panel.get("chart")
        if chart:
            unit = chart.get("unit", "")
            if unit not in chart_units:
                chart_units.append(unit)
    if relation_kinds and not any(entry.get("channel") == "line" for entry in encodings):
        encodings.append({"channel": "line", "field": "relation_kind", "legend": "Directed relation semantics", "mapping": {kind: kind for kind in relation_kinds if kind}})
    if chart_units and not any(entry.get("channel") == "length" for entry in encodings):
        encodings.append({"channel": "length", "field": "chart_value", "legend": "Position/length encodes source value", "unit": "; ".join(chart_units)})
    if not any(entry.get("channel") == "position" for entry in encodings) and content.get("panels"):
        encodings.append({"channel": "position", "field": "panel_role", "legend": "Reading order: problem → method → result → conclusion", "mapping": {str(i + 1): role for i, role in enumerate(ROLES)}})
    return encodings, mapping, replaced


def fmt(value):
    number = float(value)
    if abs(number) >= 1000 or (abs(number) < 0.001 and number != 0):
        return f"{number:.2e}"
    return f"{number:.6g}"


def data_fmt(value):
    # Plot marks retain source precision; only auxiliary scale ticks use compact rounding.
    return str(value) if isinstance(value, int) else repr(float(value))


def relation_style(kind):
    return {
        "color": {"inhibit": "#9B3A3A", "activate": "#226C86", "bind": "#66548C", "transport": "#3C7658"}.get(kind, "#52636D"),
        "dash": ' stroke-dasharray="5 3"' if kind == "transport" else "",
        "width": 2.4 if kind == "transport" else 1.5,
        "end": "bar" if kind == "inhibit" else "arrow",
        "start": ' marker-start="url(#arrow-start)"' if kind == "bind" else "",
    }


def boundary_point(center, toward, size, padding=2.0):
    dx, dy = toward[0] - center[0], toward[1] - center[1]
    candidates = []
    if abs(dx) > 1e-9:
        candidates.append((size[0] / 2 + padding) / abs(dx))
    if abs(dy) > 1e-9:
        candidates.append((size[1] / 2 + padding) / abs(dy))
    factor = min(candidates, default=0.0)
    return center[0] + dx * factor, center[1] + dy * factor


def nice_ticks(values, count=4):
    low = min(0.0, min(values))
    high = max(0.0, max(values))
    if math.isclose(low, high):
        high = low + 1.0
    raw = (high - low) / max(1, count)
    magnitude = 10 ** math.floor(math.log10(raw))
    normalized = raw / magnitude
    step = magnitude * (1 if normalized <= 1 else 2 if normalized <= 2 else 5 if normalized <= 5 else 10)
    start = math.floor(low / step) * step
    end = math.ceil(high / step) * step
    ticks = []
    current = start
    for _ in range(100):
        if current > end + step * 0.01:
            break
        ticks.append(0.0 if abs(current) < step * 1e-8 else current)
        current += step
    return ticks


class SVGRenderer:
    def __init__(self, content, layout, font_choice, source_versions):
        self.content = content
        self.layout = layout
        self.measurer = TextMeasurer(font_choice)
        self.font_choice = font_choice
        self.source_versions = source_versions
        self.layers = {name: [] for name in ("background", "panels", "zones", "edges", "nodes", "text")}
        self.report = {"text_elements": [], "shape_elements": [], "overflow": [], "out_of_bounds": [], "overlaps": []}
        self.data_map = []
        self.width = float(content.get("canvas", {}).get("width_mm", layout["canvas_mm"][0])) * MM_TO_PT
        self.height = float(content.get("canvas", {}).get("height_mm", layout["canvas_mm"][1])) * MM_TO_PT
        self.encodings, self.colors, self.colors_replaced = build_encodings(content)
        self.ids = set()

    def unique_id(self, value):
        base = slug(value)
        candidate = base
        number = 2
        while candidate in self.ids:
            candidate = f"{base}-{number}"
            number += 1
        self.ids.add(candidate)
        return candidate

    def text(self, element_id, value, x, y, w, h, size=8, fill="#17232D", weight=400, anchor="start", max_lines=3, extra=""):
        element_id = self.unique_id(element_id)
        fit = self.measurer.fit(value, w, h, size, self.layout["minimum_pt"], max_lines)
        font_size = fit["font_size"]
        actual_x = x if anchor == "start" else x + w / 2 if anchor == "middle" else x + w
        spans = []
        for index, line in enumerate(fit["lines"]):
            baseline = y + font_size + index * font_size * 1.22
            spans.append(f'<tspan x="{actual_x:.2f}" y="{baseline:.2f}">{esc(line)}</tspan>')
        self.layers["text"].append(
            f'<text id="{element_id}" font-family="{esc(self.font_choice.family)}" font-size="{font_size:.2f}" font-weight="{weight}" fill="{fill}" text-anchor="{anchor}" {extra}>' + "".join(spans) + "</text>"
        )
        box_x = actual_x if anchor == "start" else actual_x - fit["width"] / 2 if anchor == "middle" else actual_x - fit["width"]
        record = {"id": element_id, "text": str(value), "x": box_x, "y": y, "w": fit["width"], "h": fit["height"], "allowed_w": w, "allowed_h": h, "font_size_pt": font_size, "lines": fit["lines"]}
        self.report["text_elements"].append(record)
        if fit["overflow"] or fit["width"] > w + 0.1:
            self.report["overflow"].append(element_id)
        if box_x < -0.1 or box_x + fit["width"] > self.width + 0.1 or y < 0 or y + fit["height"] > self.height + 0.1:
            self.report["out_of_bounds"].append(element_id)
        return element_id

    def shape(self, markup, element_id, bbox):
        self.layers["nodes"].append(markup)
        self.report["shape_elements"].append({"id": element_id, "bbox": bbox})

    def draw_relation(self, relation, start, end, sizes, panel_ids, panel_role, index):
        x1, y1 = boundary_point(start, end, sizes[relation["from"]])
        x2, y2 = boundary_point(end, start, sizes[relation["to"]])
        kind = relation.get("kind", "sequence")
        style = relation_style(kind)
        evidence = ",".join(relation.get("evidence_ids", panel_ids))
        edge_id = self.unique_id(f"edge-{panel_role}-{index}-{relation.get('from', start[0])}-{relation.get('to', end[0])}")
        self.layers["edges"].append(f'<line id="{edge_id}" data-evidence="{esc(evidence)}" data-relation="{esc(kind)}" x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" stroke="{style["color"]}" stroke-width="{style["width"]}"{style["dash"]}{style["start"]} marker-end="url(#{style["end"]})"/>')
        if relation.get("label"):
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
            self.text(edge_id + "-label", relation["label"], mx - 35, my - 16, 70, 10, 7, style["color"], 500, "middle", 1)

    def render_items(self, panel, role, body):
        items = panel.get("items", [])
        if not items:
            return
        bx, by, bw, bh = body
        positions = {}
        sizes = {}
        count = len(items)
        slot = bw / max(1, count)
        for index, item in enumerate(items):
            node_w = min(62, max(40, slot - 9))
            node_h = min(40, max(28, bh - 19))
            if "x" in item and "y" in item:
                cx = bx + float(item["x"]) * bw
                cy = by + float(item["y"]) * bh
            else:
                cx = bx + slot * (index + 0.5)
                cy = by + min(bh * 0.45, 27)
            positions[item["id"]] = (cx, cy)
            sizes[item["id"]] = (node_w, node_h)
        relations = list(panel.get("relations", []))
        if panel.get("layout") == "flow" and not relations:
            relations = [{"from": items[i]["id"], "to": items[i + 1]["id"], "kind": "sequence", "evidence_ids": panel.get("evidence_ids", [])} for i in range(len(items) - 1)]
        for index, relation in enumerate(relations):
            if relation.get("from") in positions and relation.get("to") in positions:
                self.draw_relation(relation, positions[relation["from"]], positions[relation["to"]], sizes, panel.get("evidence_ids", []), role, index)
        for index, item in enumerate(items):
            cx, cy = positions[item["id"]]
            node_w, node_h = sizes[item["id"]]
            x, y = cx - node_w / 2, cy - node_h / 2
            item_id = self.unique_id(f"{role}-{item['id']}")
            evidence = ",".join(item.get("evidence_ids", []))
            group_color = self.colors.get(item.get("group"), "#E8F0F3")
            fill = group_color if item.get("group") else "#F3F7F8"
            stroke = "#405B68" if not item.get("group") else "#263F4C"
            common = f'id="{item_id}" data-evidence="{esc(evidence)}" data-entity="{esc(item.get("kind", "entity"))}"'
            shape = item.get("shape", "rounded")
            if shape in {"circle", "cell", "molecule", "sample"}:
                self.layers["nodes"].append(f'<ellipse {common} cx="{cx:.2f}" cy="{cy:.2f}" rx="{node_w / 2:.2f}" ry="{node_h / 2:.2f}" fill="{fill}" stroke="{stroke}" stroke-width="1.2"/>')
                if shape in {"cell", "molecule", "sample"}:
                    self.layers["nodes"].append(f'<circle cx="{cx + node_w * 0.29:.2f}" cy="{cy - node_h * 0.28:.2f}" r="{min(4, node_h * 0.10):.2f}" fill="#FFFFFF" fill-opacity="0.65" stroke="{stroke}" stroke-width="0.7"/>')
            elif shape == "hexagon":
                points = [(x + 9, y), (x + node_w - 9, y), (x + node_w, cy), (x + node_w - 9, y + node_h), (x + 9, y + node_h), (x, cy)]
                self.layers["nodes"].append(f'<polygon {common} points="' + " ".join(f"{a:.2f},{b:.2f}" for a, b in points) + f'" fill="{fill}" stroke="{stroke}" stroke-width="1.2"/>')
            elif shape == "database":
                self.layers["nodes"].append(f'<path {common} d="M{x:.2f},{y + 6:.2f} C{x:.2f},{y - 2:.2f} {x + node_w:.2f},{y - 2:.2f} {x + node_w:.2f},{y + 6:.2f} L{x + node_w:.2f},{y + node_h - 6:.2f} C{x + node_w:.2f},{y + node_h + 2:.2f} {x:.2f},{y + node_h + 2:.2f} {x:.2f},{y + node_h - 6:.2f} Z" fill="{fill}" stroke="{stroke}" stroke-width="1.2"/>')
            elif shape == "document":
                self.layers["nodes"].append(f'<path {common} d="M{x:.2f},{y:.2f} H{x + node_w - 9:.2f} L{x + node_w:.2f},{y + 9:.2f} V{y + node_h:.2f} H{x:.2f} Z M{x + node_w - 9:.2f},{y:.2f} V{y + 9:.2f} H{x + node_w:.2f}" fill="{fill}" stroke="{stroke}" stroke-width="1.2"/>')
            else:
                radius = 3 if shape in {"device", "sample"} else 8
                self.layers["nodes"].append(f'<rect {common} x="{x:.2f}" y="{y:.2f}" width="{node_w:.2f}" height="{node_h:.2f}" rx="{radius}" fill="{fill}" stroke="{stroke}" stroke-width="1.2"/>')
            self.report["shape_elements"].append({"id": item_id, "bbox": [x, y, node_w, node_h], "evidence_ids": item.get("evidence_ids", [])})
            caption = item.get("label", "")
            node_text_color = "#FFFFFF" if luma(fill) is not None and luma(fill) < 0.38 else "#17232D"
            self.text(item_id + "-label", caption, x + 3, cy - (14 if item.get("value") is not None else 9), node_w - 6, 20, 8, node_text_color, 600, "middle", 2)
            if item.get("value") is not None:
                value = data_fmt(item["value"]) if isinstance(item["value"], (int, float)) else str(item["value"])
                unit = (" " + item.get("unit", "")).rstrip()
                self.text(item_id + "-value", value + unit, x + 2, cy + 7, node_w - 4, 11, 8, node_text_color, 700, "middle", 1)
            evidence_label = ",".join(item.get("evidence_ids", []))
            evidence_w = min(45, node_w)
            self.text(item_id + "-evidence", evidence_label, x + node_w - 2 - evidence_w, y + node_h + 2, evidence_w, 9, 7, "#566973", 400, "end", 1)

    def render_chart(self, panel, role, body):
        chart = panel["chart"]
        bx, by, bw, bh = body
        series_list = chart["series"]
        label_h = 10
        legend_rows = math.ceil(len(series_list) / 2)
        for series_index, series in enumerate(series_list):
            name = series.get("name", "Series")
            color = self.colors.get(name, safe_palette(len(series_list))[series_index])
            row, col = divmod(series_index, 2)
            legend_x = bx + bw * 0.48 + col * bw * 0.26
            legend_y = by + row * 10
            self.layers["nodes"].append(f'<rect x="{legend_x:.2f}" y="{legend_y + 1:.2f}" width="6" height="6" fill="{color}" stroke="#344955" stroke-width="0.4"/>')
            self.text(f"{role}-legend-{slug(name)}", name, legend_x + 8, legend_y, bw * 0.18, label_h, 7, "#3F535E", 400, "start", 1)
        axis_label_y = by + legend_rows * 10
        self.text(role + "-y-label", chart.get("y_label", "Value") + (f" ({chart['unit']})" if chart.get("unit") else ""), bx, axis_label_y, bw * 0.72, label_h, 7, "#3F535E", 600, "start", 1)
        plot_x, plot_y = bx + 27, axis_label_y + 14
        plot_w, plot_h = max(20, bw - 36), max(15, by + bh - 19 - plot_y)
        categories = []
        for series in series_list:
            for point in series.get("points", []):
                if point["x"] not in categories:
                    categories.append(point["x"])
        numeric_x = all(isinstance(point.get("x"), (int, float)) for series in series_list for point in series.get("points", []))
        y_values = [float(point["y"]) + float(point.get("error", 0)) for series in series_list for point in series.get("points", [])]
        y_values += [float(point["y"]) - float(point.get("error", 0)) for series in series_list for point in series.get("points", [])]
        ticks = nice_ticks(y_values, count=max(1, int(plot_h // 10)))
        low, high = ticks[0], ticks[-1]
        def ypos(value):
            return plot_y + plot_h - (float(value) - low) / (high - low) * plot_h
        for tick in ticks:
            y = ypos(tick)
            self.layers["edges"].append(f'<line x1="{plot_x:.2f}" y1="{y:.2f}" x2="{plot_x + plot_w:.2f}" y2="{y:.2f}" stroke="{("#8A989F" if math.isclose(tick, 0) else "#DFE5E8")}" stroke-width="0.7"/>')
            self.text(f"{role}-ytick-{slug(fmt(tick))}", fmt(tick), bx, y - 4.5, 23, 9, 7, "#50616B", 400, "end", 1)
        self.layers["edges"].append(f'<line x1="{plot_x:.2f}" y1="{plot_y:.2f}" x2="{plot_x:.2f}" y2="{plot_y + plot_h:.2f}" stroke="#60737E" stroke-width="0.9"/>')
        continuous_x = numeric_x and chart.get("type") != "bar"
        numeric_domain = [float(p["x"]) for s in series_list for p in s.get("points", [])] if continuous_x else []
        def axis_center(value):
            if continuous_x:
                xmin, xmax = min(numeric_domain), max(numeric_domain)
                return plot_x + (0.5 if math.isclose(xmin, xmax) else (float(value) - xmin) / (xmax - xmin)) * plot_w
            category_index = categories.index(value)
            slot = plot_w / max(1, len(categories))
            return plot_x + slot * (category_index + 0.5)
        def mark_x(value, series_index=0):
            center = axis_center(value)
            if chart.get("type") != "bar":
                return center
            slot = plot_w / max(1, len(categories))
            group_width = min(20, slot * 0.68 / max(1, len(series_list)))
            return center + (series_index - (len(series_list) - 1) / 2) * group_width
        if continuous_x:
            numbers = sorted(set(float(point["x"]) for series in series_list for point in series.get("points", [])))
        else:
            numbers = []
        for series_index, series in enumerate(series_list):
            color = self.colors.get(series.get("name"), safe_palette(len(series_list))[series_index])
            points = series.get("points", [])
            if chart.get("type") == "line":
                sorted_points = sorted(points, key=lambda p: float(p["x"]) if continuous_x else categories.index(p["x"]))
            else:
                sorted_points = points
            coords = [(mark_x(point["x"], series_index), ypos(point["y"]), point) for point in sorted_points]
            if chart.get("type") == "bar":
                slot = plot_w / max(1, len(categories))
                bar_w = min(20, slot * 0.68 / max(1, len(series_list)))
                for point_index, point in enumerate(points):
                    x = mark_x(point["x"], series_index) - bar_w / 2
                    y = ypos(max(0, point["y"]))
                    zero = ypos(0)
                    height = abs(zero - ypos(point["y"]))
                    mark_id = self.unique_id(f"mark-{role}-{series_index + 1}-{point_index + 1}")
                    ids = point.get("evidence_ids") or series.get("evidence_ids", [])
                    self.layers["nodes"].append(f'<rect id="{mark_id}" data-evidence="{esc(",".join(ids))}" data-series="{esc(series.get("name"))}" data-x="{esc(point["x"])}" data-y="{esc(point["y"])}" x="{x:.2f}" y="{min(y, zero):.2f}" width="{bar_w:.2f}" height="{height:.2f}" fill="{color}" stroke="#344955" stroke-width="0.5"/>')
                    self.report["shape_elements"].append({"id": mark_id, "bbox": [x, min(y, zero), bar_w, height], "evidence_ids": ids})
                    self.data_map.append({"mark": mark_id, "chart_type": "bar", "series": series.get("name"), "x": point["x"], "y": point["y"], "error": point.get("error"), "unit": chart.get("unit", ""), "evidence_ids": ids})
                    label_y = ypos(0) - 10 if float(point["y"]) < 0 else ypos(point["y"]) - 10
                    self.text(mark_id + "-value", data_fmt(point["y"]), x - 3, label_y, bar_w + 6, 9, 7, "#263F4C", 600, "middle", 1)
            else:
                if chart.get("type") == "line" and len(coords) > 1:
                    path = " ".join(f"{x:.2f},{y:.2f}" for x, y, _ in coords)
                    self.layers["edges"].append(f'<polyline points="{path}" fill="none" stroke="{color}" stroke-width="1.7"/>')
                for point_index, (x, y, point) in enumerate(coords):
                    mark_id = self.unique_id(f"mark-{role}-{series_index + 1}-{point_index + 1}")
                    ids = point.get("evidence_ids") or series.get("evidence_ids", [])
                    self.layers["nodes"].append(f'<circle id="{mark_id}" data-evidence="{esc(",".join(ids))}" data-series="{esc(series.get("name"))}" data-x="{esc(point["x"])}" data-y="{esc(point["y"])}" cx="{x:.2f}" cy="{y:.2f}" r="3" fill="{color}" stroke="#FFFFFF" stroke-width="0.6"/>')
                    self.data_map.append({"mark": mark_id, "chart_type": chart.get("type"), "series": series.get("name"), "x": point["x"], "y": point["y"], "error": point.get("error"), "unit": chart.get("unit", ""), "evidence_ids": ids})
            for point_index, point in enumerate(points):
                if point.get("error") is not None:
                    x = mark_x(point["x"], series_index)
                    top, bottom = ypos(float(point["y"]) + float(point["error"])), ypos(float(point["y"]) - float(point["error"]))
                    self.layers["edges"].append(f'<line x1="{x:.2f}" y1="{top:.2f}" x2="{x:.2f}" y2="{bottom:.2f}" stroke="#344955" stroke-width="0.8"/><line x1="{x - 2:.2f}" y1="{top:.2f}" x2="{x + 2:.2f}" y2="{top:.2f}" stroke="#344955"/><line x1="{x - 2:.2f}" y1="{bottom:.2f}" x2="{x + 2:.2f}" y2="{bottom:.2f}" stroke="#344955"/>')
        tick_categories = numbers if continuous_x else categories
        for index, category in enumerate(tick_categories):
            x = axis_center(category)
            label = fmt(category) if isinstance(category, (int, float)) else str(category)
            self.text(f"{role}-xtick-{index + 1}", label, x - 18, plot_y + plot_h + 2, 36, 18, 7, "#50616B", 400, "middle", 2)
        if chart.get("x_label"):
            self.text(role + "-x-label", chart["x_label"], plot_x, by + bh - 9, plot_w, 10, 7, "#3F535E", 600, "middle", 1)

    def _overlap_check(self):
        boxes = self.report["text_elements"]
        for i, first in enumerate(boxes):
            for second in boxes[i + 1:]:
                overlap_w = min(first["x"] + first["w"], second["x"] + second["w"]) - max(first["x"], second["x"])
                overlap_h = min(first["y"] + first["h"], second["y"] + second["h"]) - max(first["y"], second["y"])
                if overlap_w > 1.0 and overlap_h > 1.0:
                    self.report["overlaps"].append([first["id"], second["id"], round(overlap_w * overlap_h, 2)])

    def render(self, output_path):
        w, h = self.width, self.height
        metadata = {
            "case_id": self.content.get("case_id"),
            "content_sha256": hashlib.sha256(json.dumps(self.content, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
            "reading_order": ROLES,
            "source_versions": [{"source_id": item.get("source_id"), "sha256": item.get("sha256")} for item in self.source_versions],
            "evidence_bindings": {item.get("id"): item.get("evidence_ids", []) for panel in self.content.get("panels", []) for item in panel.get("items", [])},
        }
        self.layers["background"].append(f'<rect id="canvas-background" x="0" y="0" width="{w:.2f}" height="{h:.2f}" fill="#FFFFFF"/>')
        margin = self.layout["margin_pt"]
        self.text("figure-title", self.content["title"], margin, 5, w - 2 * margin, 20, self.layout["title_pt"], "#142E3B", 700, "start", 1)
        if self.content.get("subtitle"):
            self.text("figure-subtitle", self.content["subtitle"], margin, 24, w - 2 * margin, 10, self.layout["subtitle_pt"], "#59707B", 400, "start", 1)
        panel_y0 = self.layout["header_pt"]
        footer_h = self.layout["footer_pt"]
        gap = self.layout["gutter_pt"]
        panel_w = (w - 2 * margin - gap) / 2
        panel_h = (h - panel_y0 - footer_h - margin - gap) / 2
        role_titles = dict(self.layout["role_titles"])
        if str(self.content.get("language", "")).lower().startswith("zh"):
            role_titles.update({"problem": "问题", "method": "方法", "result": "结果", "conclusion": "结论"})
        panels_by_role = {panel["role"]: panel for panel in self.content.get("panels", [])}
        for index, role in enumerate(ROLES):
            panel = panels_by_role[role]
            col, row = index % 2, index // 2
            x = margin + col * (panel_w + gap)
            y = panel_y0 + row * (panel_h + gap)
            color = self.layout["role_colors"][role]
            self.layers["panels"].append(f'<g id="panel-{role}" data-role="{role}" data-reading-order="{index + 1}" data-evidence="{esc(",".join(panel.get("evidence_ids", [])))}"><rect x="{x:.2f}" y="{y:.2f}" width="{panel_w:.2f}" height="{panel_h:.2f}" rx="7" fill="#FFFFFF" stroke="#D5DEE2" stroke-width="0.9"/><rect x="{x:.2f}" y="{y:.2f}" width="4" height="{panel_h:.2f}" rx="2" fill="{color}"/></g>')
            self.layers["panels"].append(f'<circle cx="{x + 15:.2f}" cy="{y + 13:.2f}" r="8" fill="{color}"/>')
            self.text(f"order-{role}", str(index + 1), x + 9, y + 8, 12, 10, 7.2, "#FFFFFF", 700, "middle", 1)
            self.text(f"title-{role}", role_titles[role], x + 28, y + 5, panel_w - 36, 16, self.layout["panel_title_pt"], color, 700, "start", 1)
            self.text(f"claim-{role}", panel["claim"], x + 10, y + 24, panel_w - 20, 21, self.layout["claim_pt"], "#20343E", 600, "start", 2)
            body = (x + 10, y + 48, panel_w - 20, panel_h - 55)
            for zone in panel.get("zones", []):
                zx, zy = body[0] + zone["x"] * body[2], body[1] + zone["y"] * body[3]
                zw, zh = zone["w"] * body[2], zone["h"] * body[3]
                zone_id = self.unique_id(f"zone-{role}-{zone['id']}")
                self.layers["zones"].append(f'<rect id="{zone_id}" data-evidence="{esc(",".join(zone.get("evidence_ids", [])))}" x="{zx:.2f}" y="{zy:.2f}" width="{zw:.2f}" height="{zh:.2f}" rx="5" fill="#F2F5F6" stroke="#A7B5BC" stroke-dasharray="3 2"/>')
                self.text(zone_id + "-label", zone["label"], zx + 3, zy + 2, zw - 6, 9, 7, "#566973", 500, "start", 1)
            if panel.get("chart"):
                self.render_chart(panel, role, body)
            else:
                self.render_items(panel, role, body)
            if panel.get("scale"):
                scale = panel["scale"]
                length = float(scale["length_pt"]) if "length_pt" in scale else None
                right = x + panel_w - 15
                sx = right - length if length is not None else right - 28
                sy = y + panel_h - 7
                scale_id = self.unique_id(f"scale-{role}")
                if length is not None:
                    self.layers["nodes"].append(f'<line id="{scale_id}-line" data-evidence="{esc(",".join(scale.get("evidence_ids", [])))}" x1="{sx:.2f}" y1="{sy:.2f}" x2="{right:.2f}" y2="{sy:.2f}" stroke="#273D48" stroke-width="2.2"/>')
                label_w = min(100, panel_w - 20)
                label_center = sx + length / 2 if length is not None else right - 30
                label_id = self.text(scale_id + "-label", scale["label"], label_center - label_w / 2, sy - 11, label_w, 9, 7, "#273D48", 600, "middle", 1)
                self.data_map.append({"mark": scale_id + "-line" if length is not None else label_id, "chart_type": "scale_bar" if length is not None else "scale_label", "label": scale["label"], "source_value": scale.get("mapping", {}).get("source_value") if length is not None else None, "display_length_pt": length, "mapping": scale.get("mapping") if length is not None else None, "evidence_ids": scale.get("evidence_ids", [])})
        used_relations = []
        for panel in self.content.get("panels", []):
            if panel.get("layout") == "flow" and "sequence" not in used_relations:
                used_relations.append("sequence")
            for relation in panel.get("relations", []):
                if relation.get("kind") not in used_relations:
                    used_relations.append(relation["kind"])
        legend_x = margin
        footer_y = h - footer_h + 6
        for kind in used_relations[:5]:
            style = relation_style(kind)
            self.layers["edges"].append(f'<line x1="{legend_x:.2f}" y1="{footer_y + 4:.2f}" x2="{legend_x + 16:.2f}" y2="{footer_y + 4:.2f}" stroke="{style["color"]}" stroke-width="{style["width"]}"{style["dash"]}{style["start"]} marker-end="url(#{style["end"]})"/>')
            label = self.layout["legend_labels"].get(kind, kind)
            self.text(f"footer-legend-{kind}", label, legend_x + 20, footer_y, 53, 10, 7, "#52636D", 400, "start", 1)
            legend_x += 75
        evidence_note = "IDs link artwork to evidence.json; source hashes record versions"
        self.text("evidence-note", evidence_note, margin, h - 12, w - 2 * margin, 9, 7, "#657680", 400, "end", 1)
        defs = '''<defs>
<marker id="arrow" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto" markerUnits="strokeWidth"><path d="M0,0 L7,3.5 L0,7 Z" fill="#52636D"/></marker>
<marker id="arrow-start" markerWidth="7" markerHeight="7" refX="1" refY="3.5" orient="auto" markerUnits="strokeWidth"><path d="M7,0 L0,3.5 L7,7 Z" fill="#52636D"/></marker>
<marker id="bar" markerWidth="6" markerHeight="8" refX="1" refY="4" orient="auto" markerUnits="strokeWidth"><path d="M1,0 L1,8" stroke="#9B3A3A" stroke-width="1.4"/></marker>
</defs>'''
        layer_markup = []
        for name, elements in self.layers.items():
            layer_markup.append(f'<g id="layer-{name}" inkscape:groupmode="layer" inkscape:label="{name}">' + "".join(elements) + "</g>")
        svg = f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" width="{w / MM_TO_PT:.3f}mm" height="{h / MM_TO_PT:.3f}mm" viewBox="0 0 {w:.3f} {h:.3f}" role="img" aria-labelledby="svg-title svg-desc">
<title id="svg-title">{esc(self.content["title"])}</title><desc id="svg-desc">Four-panel source-bound scientific graphical abstract. Reading order: problem, method, result, conclusion.</desc>
<metadata id="source-metadata">{esc(json.dumps(metadata, ensure_ascii=False, sort_keys=True))}</metadata>{defs}{''.join(layer_markup)}</svg>'''
        Path(output_path).write_text(svg, encoding="utf-8")
        self._overlap_check()
        self.report.update({"canvas_pt": [w, h], "canvas_mm": [w / MM_TO_PT, h / MM_TO_PT], "font_family": self.font_choice.family, "font_file": self.font_choice.file, "minimum_font_pt": min((item["font_size_pt"] for item in self.report["text_elements"]), default=0), "text_count": len(self.report["text_elements"]), "editable_text": True, "colors_replaced_for_gray": self.colors_replaced})
        return self.encodings, self.data_map, self.report


def render_graphical_abstract(content, layout, font_choice, source_versions, output_path):
    renderer = SVGRenderer(content, layout, font_choice, source_versions)
    return renderer.render(output_path)


def _signature(element):
    return (element.tag, tuple(sorted(element.attrib.items())), element.text, element.tail)


def apply_svg_edits(source_path, edit, output_path):
    source_path = Path(source_path)
    if not source_path.is_file():
        raise ValueError(f"source SVG does not exist: {source_path}")
    raw = source_path.read_bytes()
    namespaces = dict(re.findall(rb"xmlns:([A-Za-z_][\w.-]*)=[\"']([^\"']+)[\"']", raw[:12000]))
    default_namespace = re.search(rb"xmlns=[\"']([^\"']+)[\"']", raw[:12000])
    if default_namespace:
        ET.register_namespace("", default_namespace.group(1).decode())
    for prefix, uri in namespaces.items():
        ET.register_namespace(prefix.decode(), uri.decode())
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
    tree = ET.parse(source_path, parser=parser)
    root = tree.getroot()
    original_elements = list(root.iter())
    original = {id(element): _signature(element) for element in original_elements}
    original_by_id = {element.attrib["id"]: element for element in original_elements if "id" in element.attrib}
    if len(original_by_id) != sum(1 for element in original_elements if "id" in element.attrib):
        raise ValueError("source SVG contains duplicate IDs")
    allowed, removed, change_log = set(), set(), []

    def current_ids(tree_root=None):
        tree_root = root if tree_root is None else tree_root
        return {element.attrib["id"]: element for element in tree_root.iter() if "id" in element.attrib}

    def target_element(operation):
        target = operation.get("target") if operation.get("op") != "add_text" else operation.get("parent", operation.get("target"))
        element = current_ids().get(target)
        if element is None:
            raise ValueError(f"source SVG target ID not found or no longer attached: {target}")
        return target, element

    def allow_subtree(element):
        for node in element.iter():
            allowed.add(id(node))

    for index, operation in enumerate(edit.get("operations", []), 1):
        op = operation.get("op")
        target, element = target_element(operation)
        before = "".join(element.itertext()) if op == "set_text" else element.attrib.get(str(operation.get("name")), None)
        if op == "set_text":
            value = str(operation.get("value", ""))
            first_span = next((child for child in element.iter() if child is not element and child.tag.split("}")[-1] == "tspan"), None)
            for node in element.iter():
                node.text = ""
                if node is not element:
                    node.tail = ""
            # Keep the original text carrier so all tspan geometry and presentation attributes survive.
            (first_span if first_span is not None else element).text = value
            allow_subtree(element)
        elif op == "set_attribute":
            name = operation.get("name")
            if not name or name == "id":
                raise ValueError("set_attribute requires a non-id name")
            inheritable = name in {"transform", "style", "fill", "stroke", "opacity", "display", "visibility"} or name.startswith("font-")
            if inheritable and len(list(element)):
                if not operation.get("allow_descendant_effects"):
                    raise ValueError(f"container visual edit {name!r} requires allow_descendant_effects=true")
                allow_subtree(element)
            element.set(name, str(operation.get("value", "")))
            allowed.add(id(element))
        elif op == "remove":
            parent = next((candidate for candidate in root.iter() if element in list(candidate)), None)
            if parent is None:
                raise ValueError("cannot remove SVG root")
            allow_subtree(element)
            removed.update(id(node) for node in element.iter())
            parent.remove(element)
            before = ET.tostring(element, encoding="unicode")[:500]
        elif op == "add_text":
            new_id = operation.get("id")
            if not new_id or new_id in original_by_id or new_id in current_ids():
                raise ValueError("add_text requires a new unique id")
            namespace = root.tag.split("}")[0] + "}" if root.tag.startswith("{") else ""
            node = ET.Element(namespace + "text", {"id": new_id, "x": str(operation.get("x", 0)), "y": str(operation.get("y", 0)), "font-size": str(operation.get("font_size", 8)), "fill": str(operation.get("color", "#17232D"))})
            node.text = str(operation.get("value", ""))
            element.append(node)
            before = None
        else:
            raise ValueError(f"unsupported SVG edit operation: {op}")
        change_log.append({"file": Path(output_path).name, "operation_index": index, "operation": op, "target": target, "before": before, "after": operation.get("value"), "reason": operation.get("reason", "source-bound requested edit"), "evidence_ids": operation.get("evidence_ids", []), "mapping": operation.get("mapping")})

    def verify_effects(tree_root):
        attached = current_ids(tree_root)
        for operation in edit.get("operations", []):
            op = operation.get("op")
            target = operation.get("target") if op != "add_text" else operation.get("id")
            if op == "remove":
                if operation.get("target") in attached:
                    raise ValueError(f"removed target remains in output: {operation.get('target')}")
                continue
            element = attached.get(target)
            if element is None:
                raise ValueError(f"edited target is absent from output: {target}")
            if op == "set_text" and "".join(element.itertext()) != str(operation.get("value", "")):
                raise ValueError(f"text edit did not produce exact target text: {target}")
            if op == "add_text" and "".join(element.itertext()) != str(operation.get("value", "")):
                raise ValueError(f"added text missing or altered: {target}")
            if op == "set_attribute" and element.attrib.get(operation.get("name")) != str(operation.get("value", "")):
                raise ValueError(f"attribute edit did not persist: {target}")

    verify_effects(root)
    failures = []
    for element in original_elements:
        identity = id(element)
        if identity in removed:
            continue
        if identity not in allowed and _signature(element) != original[identity]:
            failures.append(str(element.attrib.get("id", element.tag)))
    attached_ids = list(current_ids())
    for preserve_id in edit.get("preserve_ids", []):
        if preserve_id not in original_by_id:
            failures.append(f"preserve id absent from source: {preserve_id}")
        elif preserve_id not in attached_ids:
            failures.append(f"preserve id removed: {preserve_id}")
    if len(attached_ids) != len(set(attached_ids)):
        failures.append("edited SVG contains duplicate IDs")
    if failures:
        raise ValueError("source preservation check failed: " + "; ".join(failures[:12]))
    tree.write(output_path, encoding="utf-8", xml_declaration=True)
    verify_effects(ET.parse(output_path).getroot())
    return change_log, {"result": "pass", "original_nodes": len(original_elements), "changed_or_removed_nodes": len(allowed | removed), "preserved_nodes": len(original_elements) - len(removed) - len([identity for identity in allowed if identity not in removed]), "preserved_ids_checked": edit.get("preserve_ids", []), "untargeted_signature_changes": failures, "post_serialization_effects": "pass"}
