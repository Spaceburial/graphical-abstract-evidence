import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time
import zipfile
import xml.etree.ElementTree as ET

TEXT_SUFFIXES = {".md", ".txt", ".csv", ".tsv", ".json", ".yaml", ".yml", ".xml", ".svg", ".py", ".r", ".tex"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".bmp"}
MAX_TEXT = 2_000_000


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_stem(value):
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value)).strip("._")
    return (text or "source")[:90]


def case_identifier(case, case_path):
    for key in ("case_id", "caseId", "id", "identifier"):
        value = case.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value)
    return Path(case_path).parent.name or "unknown_case"


def find_task(case, case_path):
    base = Path(case_path).resolve().parent
    candidates = []
    for key in ("task_file", "task_path", "instruction_file"):
        value = case.get(key)
        if isinstance(value, str):
            candidates.append(Path(value) if Path(value).is_absolute() else base / value)
    candidates.extend([base / "task.md", Path("/input/task.md")])
    for path in candidates:
        if path.is_file():
            return path.resolve()
    return None


def find_contract(case):
    for key in ("output_contract", "outputContract", "contract", "contracts"):
        value = case.get(key)
        if value not in (None, ""):
            if key in ("contract", "contracts") and isinstance(value, dict):
                for nested in ("output_contract", "outputContract", "outputs", "result"):
                    if nested in value:
                        return value[nested]
            return value
    spec = case.get("spec")
    if isinstance(spec, dict):
        for key in ("output_contract", "outputContract", "outputs"):
            if key in spec:
                return spec[key]
    return {}


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from _strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from _strings(child)


def discover_files(case, case_path, task_path, excluded=None):
    base = Path(case_path).resolve().parent
    excluded = {Path(p).resolve() for p in (excluded or []) if p}
    excluded.update({Path(case_path).resolve()})
    if task_path:
        excluded.add(Path(task_path).resolve())
    ordered = []

    def add(path):
        try:
            path = Path(path).expanduser().resolve()
        except (OSError, RuntimeError):
            return
        if path in excluded or not path.is_file() or path in ordered:
            return
        ordered.append(path)

    for text in _strings(case):
        if len(text) > 4096 or "\n" in text:
            continue
        candidate = Path(text) if Path(text).is_absolute() else base / text
        if candidate.is_file():
            add(candidate)
    if base.is_dir():
        for path in sorted(base.rglob("*")):
            if len(ordered) >= 96:
                break
            if any(part.startswith(".") for part in path.relative_to(base).parts):
                continue
            if path.is_file() and path.stat().st_size <= 200_000_000:
                add(path)
    return ordered


def _run_text(command, timeout=60):
    try:
        completed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=False)
        return completed.returncode, completed.stdout.decode("utf-8", "replace"), completed.stderr.decode("utf-8", "replace")[:1000]
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s"
    except OSError as exc:
        return 127, "", str(exc)[:1000]


def extract_pdf(path):
    errors = []
    if shutil.which("pdftotext"):
        code, text, error = _run_text(["pdftotext", "-layout", str(path), "-"], 90)
        if code == 0 and text.strip():
            return text, "pdftotext", errors
        errors.append("pdftotext: " + error)
    if shutil.which("mutool"):
        code, text, error = _run_text(["mutool", "draw", "-F", "txt", "-o", "-", str(path)], 90)
        if code == 0 and text.strip():
            return text, "mutool", errors
        errors.append("mutool: " + error)
    try:
        import fitz
        with fitz.open(str(path)) as document:
            text = "\f".join(page.get_text() for page in document)
        if text.strip():
            return text, "pymupdf", errors
        errors.append("pymupdf: no extractable text")
    except Exception as exc:
        errors.append("pymupdf: " + str(exc)[:300])
    return "", "unavailable", errors


def extract_xlsx(path):
    try:
        import openpyxl
        workbook = openpyxl.load_workbook(path, read_only=True, data_only=False)
        chunks = []
        for sheet in workbook.worksheets:
            chunks.append(f"=== SHEET: {sheet.title} ===")
            for row in sheet.iter_rows():
                cells = []
                for cell in row:
                    if cell.value is not None:
                        value = str(cell.value).replace("\n", " ")
                        cells.append(f"{cell.coordinate}={value}")
                if cells:
                    chunks.append("Row " + str(row[0].row) + "\t" + "\t".join(cells))
        workbook.close()
        return "\n".join(chunks), "openpyxl", []
    except Exception as exc:
        error = "openpyxl: " + str(exc)[:300]
    try:
        with zipfile.ZipFile(path) as archive:
            shared = []
            if "xl/sharedStrings.xml" in archive.namelist():
                root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
                shared = ["".join(node.itertext()) for node in root]
            chunks = []
            for name in sorted(n for n in archive.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")):
                root = ET.fromstring(archive.read(name))
                chunks.append("=== " + name + " ===")
                for row in root.iter():
                    if not row.tag.endswith("}row"):
                        continue
                    cells = []
                    for cell in row:
                        if not cell.tag.endswith("}c"):
                            continue
                        ref = cell.attrib.get("r", "cell")
                        value_node = next((n for n in cell if n.tag.endswith("}v")), None)
                        inline_node = next((n for n in cell if n.tag.endswith("}is")), None)
                        value = ""
                        if inline_node is not None:
                            value = "".join(inline_node.itertext())
                        elif value_node is not None:
                            value = value_node.text or ""
                            if cell.attrib.get("t") == "s" and value.isdigit() and int(value) < len(shared):
                                value = shared[int(value)]
                        if value:
                            cells.append(f"{ref}={value}")
                    if cells:
                        chunks.append("Row " + row.attrib.get("r", "?") + "\t" + "\t".join(cells))
            return "\n".join(chunks), "ooxml", [error]
    except Exception as fallback:
        return "", "unavailable", [error, "ooxml: " + str(fallback)[:300]]


def extract_office(path):
    chunks = []
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if path.suffix.lower() == ".docx":
                selected = ["word/document.xml"]
            else:
                selected = sorted(n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n))
            for name in selected:
                if name not in names:
                    continue
                root = ET.fromstring(archive.read(name))
                chunks.append("=== " + name + " ===")
                for paragraph in root.iter():
                    if paragraph.tag.endswith("}p"):
                        text = "".join(paragraph.itertext()).strip()
                        if text:
                            chunks.append(text)
        return "\n".join(chunks), "ooxml", []
    except Exception as exc:
        return "", "unavailable", [str(exc)[:300]]


def extract_sources(files, work_dir):
    source_dir = Path(work_dir) / "sources"
    source_dir.mkdir(parents=True, exist_ok=True)
    index = []
    notes = []
    extraction_deadline = time.monotonic() + 300
    for number, path in enumerate(files, 1):
        source_id = f"S{number}"
        entry = {
            "source_id": source_id,
            "name": path.name,
            "path": str(path),
            "suffix": path.suffix.lower(),
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
            "extract": None,
            "extractor": None,
            "status": "metadata_only",
            "notes": []
        }
        if time.monotonic() >= extraction_deadline:
            entry["status"] = "partial"
            entry["notes"].append("shared source-extraction deadline exhausted; inspect original manually")
            index.append(entry)
            notes.append(f"{source_id} {path.name}: extraction deadline exhausted")
            continue
        text = ""
        extractor = None
        errors = []
        suffix = path.suffix.lower()
        if suffix == ".pdf":
            text, extractor, errors = extract_pdf(path)
        elif suffix in {".xlsx", ".xlsm"}:
            text, extractor, errors = extract_xlsx(path)
        elif suffix in {".docx", ".pptx"}:
            text, extractor, errors = extract_office(path)
        elif suffix in TEXT_SUFFIXES or suffix == "":
            raw = path.read_bytes()[:MAX_TEXT]
            text = raw.decode("utf-8-sig", "replace")
            extractor = "text"
            if path.stat().st_size > MAX_TEXT:
                errors.append(f"text bounded to {MAX_TEXT} bytes")
        elif suffix in IMAGE_SUFFIXES:
            extractor = "image_metadata"
            try:
                from PIL import Image
                with Image.open(path) as image:
                    text = f"IMAGE {path.name}\nformat={image.format}\nwidth={image.width}\nheight={image.height}\nmode={image.mode}\n"
                    entry["image"] = {"width": image.width, "height": image.height, "mode": image.mode, "format": image.format}
            except Exception as exc:
                errors.append("image metadata: " + str(exc)[:300])
        else:
            errors.append("no text extractor for this suffix; inspect original artifact if relevant")
        entry["notes"].extend(errors)
        if text:
            extract_path = source_dir / f"{source_id}_{safe_stem(path.stem)}.txt"
            if suffix == ".pdf":
                pages = text.split("\f")
                text = "\n".join(f"=== PAGE {i} ===\n{page.strip()}" for i, page in enumerate(pages, 1) if page.strip())
                entry["pages_with_text"] = len([p for p in pages if p.strip()])
            bounded = text[:MAX_TEXT]
            extract_path.write_text(bounded, encoding="utf-8")
            entry["extract"] = str(extract_path)
            entry["extractor"] = extractor
            entry["status"] = "ok"
            if suffix == ".pdf" and len(re.sub(r"\s", "", bounded)) < 400:
                entry["status"] = "partial"
                entry["notes"].append("low extracted text; possible scanned PDF requiring OCR/visual inspection")
            if suffix in IMAGE_SUFFIXES:
                entry["status"] = "partial"
                entry["notes"].append("metadata only: scientific image content still requires visual inspection or OCR")
        else:
            entry["status"] = "partial" if errors else "metadata_only"
            entry["extractor"] = extractor
        index.append(entry)
        notes.extend(f"{source_id} {path.name}: {note}" for note in entry["notes"])
    write_json(Path(work_dir) / "source_index.json", {"sources": index, "notes": notes})
    return index, notes


def environment_probe(out_dir):
    libraries = {}
    for name in ("PIL", "fontTools", "cairosvg", "fitz", "openpyxl", "lxml", "pypdf"):
        libraries[name] = bool(importlib.util.find_spec(name))
    commands = {name: shutil.which(name) for name in ("pdftotext", "pdftoppm", "pdfinfo", "pdffonts", "mutool", "rsvg-convert", "libreoffice", "soffice", "fc-match", "fc-list")}
    fonts = []
    if shutil.which("fc-list"):
        code, text, _ = _run_text(["fc-list", ":lang=zh", "family", "file"], 15)
        if code == 0:
            fonts = sorted(set(text.splitlines()))[:24]
    probe = {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "libraries": libraries,
        "commands": commands,
        "chinese_fonts_sample": fonts,
        "note": "Observed local capabilities only; no availability is inferred for an unreported dependency."
    }
    write_json(Path(out_dir) / "probe.json", probe)
    return probe
