import binascii
import importlib.util
import json
import math
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile


def run_command(command, timeout=90, cwd=None):
    try:
        completed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, cwd=cwd, check=False)
        return completed.returncode, completed.stdout.decode("utf-8", "replace")[-1800:], completed.stderr.decode("utf-8", "replace")[-1800:]
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s"
    except OSError as exc:
        return 127, "", str(exc)


def attempt_record(stage, backend, success, detail=""):
    return {"stage": stage, "backend": backend, "result": "pass" if success else "fail", "detail": str(detail)[:1800]}


def svg_to_pdf(svg_path, pdf_path):
    attempts = []
    svg_path, pdf_path = Path(svg_path), Path(pdf_path)
    if importlib.util.find_spec("cairosvg"):
        try:
            import cairosvg
            cairosvg.svg2pdf(url=str(svg_path), write_to=str(pdf_path))
            success = pdf_path.is_file() and pdf_path.stat().st_size > 500
            attempts.append(attempt_record("svg_to_pdf", "cairosvg", success, f"bytes={pdf_path.stat().st_size if pdf_path.exists() else 0}"))
            if success:
                return attempts, "cairosvg"
        except Exception as exc:
            attempts.append(attempt_record("svg_to_pdf", "cairosvg", False, str(exc)))
    if shutil.which("rsvg-convert"):
        code, out, err = run_command(["rsvg-convert", "-f", "pdf", "-o", str(pdf_path), str(svg_path)])
        success = code == 0 and pdf_path.is_file() and pdf_path.stat().st_size > 500
        attempts.append(attempt_record("svg_to_pdf", "rsvg-convert", success, err or out))
        if success:
            return attempts, "rsvg-convert"
    office = shutil.which("libreoffice") or shutil.which("soffice")
    if office:
        profile = tempfile.mkdtemp(prefix="ga-lo-profile-")
        uri = Path(profile).resolve().as_uri()
        code, out, err = run_command([office, "--headless", f"-env:UserInstallation={uri}", "--convert-to", "pdf", "--outdir", str(pdf_path.parent), str(svg_path)], 120)
        success = code == 0 and pdf_path.is_file() and pdf_path.stat().st_size > 500
        attempts.append(attempt_record("svg_to_pdf", "libreoffice", success, (out + "\n" + err).strip()))
        if success:
            return attempts, "libreoffice"
    if importlib.util.find_spec("fitz"):
        try:
            import fitz
            document = fitz.open(str(svg_path))
            pdf_path.write_bytes(document.convert_to_pdf())
            document.close()
            success = pdf_path.is_file() and pdf_path.stat().st_size > 500
            attempts.append(attempt_record("svg_to_pdf", "pymupdf", success, f"bytes={pdf_path.stat().st_size}"))
            if success:
                return attempts, "pymupdf"
        except Exception as exc:
            attempts.append(attempt_record("svg_to_pdf", "pymupdf", False, str(exc)))
    if not attempts:
        attempts.append(attempt_record("svg_to_pdf", "none", False, "no SVG-to-PDF backend found"))
    return attempts, None


def pdf_to_png(pdf_path, png_path, dpi):
    attempts = []
    pdf_path, png_path = Path(pdf_path), Path(png_path)
    if shutil.which("pdftoppm"):
        code, out, err = run_command(["pdftoppm", "-f", "1", "-singlefile", "-r", str(dpi), "-png", str(pdf_path), str(png_path.with_suffix(""))], 120)
        success = code == 0 and png_path.is_file() and png_path.stat().st_size > 1000
        attempts.append(attempt_record("pdf_to_png", "pdftoppm", success, err or out))
        if success:
            return attempts, "pdftoppm"
    if shutil.which("mutool"):
        code, out, err = run_command(["mutool", "draw", "-F", "png", "-r", str(dpi), "-o", str(png_path), str(pdf_path), "1"], 120)
        success = code == 0 and png_path.is_file() and png_path.stat().st_size > 1000
        attempts.append(attempt_record("pdf_to_png", "mutool", success, err or out))
        if success:
            return attempts, "mutool"
    if importlib.util.find_spec("fitz"):
        try:
            import fitz
            with fitz.open(str(pdf_path)) as document:
                pixmap = document[0].get_pixmap(matrix=fitz.Matrix(dpi / 72, dpi / 72), alpha=False)
                pixmap.save(str(png_path))
            success = png_path.is_file() and png_path.stat().st_size > 1000
            attempts.append(attempt_record("pdf_to_png", "pymupdf", success, f"bytes={png_path.stat().st_size}"))
            if success:
                return attempts, "pymupdf"
        except Exception as exc:
            attempts.append(attempt_record("pdf_to_png", "pymupdf", False, str(exc)))
    return attempts, None


def svg_to_png(svg_path, png_path, dpi, canvas_mm):
    if not importlib.util.find_spec("cairosvg"):
        return [attempt_record("svg_to_png", "cairosvg", False, "library unavailable")], None
    try:
        import cairosvg
        width = round(float(canvas_mm[0]) / 25.4 * dpi)
        height = round(float(canvas_mm[1]) / 25.4 * dpi)
        cairosvg.svg2png(url=str(svg_path), write_to=str(png_path), output_width=width, output_height=height)
        success = Path(png_path).is_file() and Path(png_path).stat().st_size > 1000
        return [attempt_record("svg_to_png", "cairosvg", success, f"target={width}x{height}")], "cairosvg" if success else None
    except Exception as exc:
        return [attempt_record("svg_to_png", "cairosvg", False, str(exc))], None


def set_png_dpi(path, dpi):
    path = Path(path)
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("not a PNG")
    ppm = round(dpi / 0.0254)
    chunk = struct.pack(">IIB", ppm, ppm, 1)
    payload = b"pHYs" + chunk
    encoded = struct.pack(">I", len(chunk)) + payload + struct.pack(">I", binascii.crc32(payload) & 0xFFFFFFFF)
    offset = 8
    output = bytearray(data[:8])
    inserted = False
    while offset + 12 <= len(data):
        length = struct.unpack(">I", data[offset:offset + 4])[0]
        kind = data[offset + 4:offset + 8]
        whole = data[offset:offset + 12 + length]
        offset += 12 + length
        if kind == b"pHYs":
            continue
        output.extend(whole)
        if kind == b"IHDR" and not inserted:
            output.extend(encoded)
            inserted = True
    if not inserted:
        raise ValueError("PNG IHDR missing")
    path.write_bytes(output)


def inspect_png(path, requested_dpi, expected_mm=None):
    path = Path(path)
    result = {"file": path.name, "exists": path.is_file(), "bytes": path.stat().st_size if path.exists() else 0}
    if not result["exists"]:
        result.update({"result": "fail", "problems": ["missing PNG"]})
        return result
    data = path.read_bytes()
    problems = []
    if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) < 33:
        result.update({"result": "fail", "problems": ["invalid PNG signature/header"]})
        return result
    width, height = struct.unpack(">II", data[16:24])
    result["pixels"] = [width, height]
    dpi = None
    offset = 8
    while offset + 12 <= len(data):
        length = struct.unpack(">I", data[offset:offset + 4])[0]
        kind = data[offset + 4:offset + 8]
        if kind == b"pHYs" and length == 9:
            xppm, yppm, unit = struct.unpack(">IIB", data[offset + 8:offset + 17])
            if unit == 1:
                dpi = (xppm + yppm) * 0.0254 / 2
            break
        offset += length + 12
    result["dpi"] = round(dpi, 2) if dpi else None
    if dpi is None or abs(dpi - requested_dpi) > 0.2:
        problems.append(f"DPI {dpi} does not match requested {requested_dpi}")
    if expected_mm:
        expected = [round(expected_mm[0] / 25.4 * requested_dpi), round(expected_mm[1] / 25.4 * requested_dpi)]
        result["expected_pixels"] = expected
        if abs(width - expected[0]) > 2 or abs(height - expected[1]) > 2:
            problems.append(f"pixel dimensions {width}x{height} differ from expected {expected}")
    try:
        from PIL import Image, ImageStat
        with Image.open(path) as image:
            image.verify()
        with Image.open(path) as image:
            gray = image.convert("L")
            histogram = gray.histogram()
            total = sum(histogram)
            white = sum(histogram[245:]) / total if total else 1
            nonwhite = 1 - white
            extrema = gray.getextrema()
            result.update({"white_space_ratio": round(white, 4), "nonwhite_fraction": round(nonwhite, 4), "gray_extrema": list(extrema)})
            if extrema[0] == extrema[1] or nonwhite < 0.0005:
                problems.append("blank or nearly blank raster")
    except ImportError:
        if result["bytes"] < 1000:
            problems.append("PNG below non-blank size floor; pixel inspection unavailable")
    except Exception as exc:
        problems.append("PNG decode failed: " + str(exc)[:200])
    result["problems"] = problems
    result["result"] = "pass" if not problems else "fail"
    return result


def make_gray(png_path, pdf_path, gray_path, dpi):
    try:
        from PIL import Image
        with Image.open(png_path) as image:
            gray = image.convert("L")
            gray.save(gray_path, dpi=(dpi, dpi))
        set_png_dpi(gray_path, dpi)
        return attempt_record("grayscale", "pillow", True, "Rec. 709 luma check uses encodings; preview is an L-mode render"), "pillow"
    except ImportError:
        pass
    except Exception as exc:
        return attempt_record("grayscale", "pillow", False, str(exc)), None
    if Path(pdf_path).is_file() and shutil.which("pdftoppm"):
        code, out, err = run_command(["pdftoppm", "-f", "1", "-singlefile", "-gray", "-r", str(dpi), "-png", str(pdf_path), str(gray_path.with_suffix(""))], 120)
        if code == 0 and Path(gray_path).is_file():
            set_png_dpi(gray_path, dpi)
            return attempt_record("grayscale", "pdftoppm", True, ""), "pdftoppm"
        return attempt_record("grayscale", "pdftoppm", False, err or out), None
    return attempt_record("grayscale", "none", False, "Pillow and PDF grayscale fallback unavailable"), None


def inspect_pdf(path):
    path = Path(path)
    report = {"file": path.name, "exists": path.is_file(), "bytes": path.stat().st_size if path.exists() else 0}
    if not report["exists"]:
        report["result"] = "fail"
        return report
    if shutil.which("pdfinfo"):
        code, out, err = run_command(["pdfinfo", str(path)], 30)
        report["pdfinfo_result"] = "pass" if code == 0 else "fail"
        if code == 0:
            pages = re.search(r"^Pages:\s+(\d+)", out, re.MULTILINE)
            size = re.search(r"^Page size:\s+([\d.]+) x ([\d.]+) pts", out, re.MULTILINE)
            report["pages"] = int(pages.group(1)) if pages else None
            report["page_size_pt"] = [float(size.group(1)), float(size.group(2))] if size else None
        else:
            report["error"] = err
    if shutil.which("pdffonts"):
        code, out, err = run_command(["pdffonts", str(path)], 30)
        fonts = []
        if code == 0:
            for line in out.splitlines()[2:]:
                if not line.strip():
                    continue
                match = re.search(r"\s+(yes|no)\s+(yes|no)\s+(yes|no)\s+\d+\s+\d+\s*$", line)
                fonts.append({"name": line.split()[0], "embedded": match.group(1) == "yes" if match else None, "record": line})
            report["fonts"] = fonts
            report["all_fonts_embedded"] = bool(fonts) and all(font["embedded"] is True for font in fonts)
        else:
            report["font_error"] = err
    report["result"] = "pass" if report.get("pdfinfo_result", "pass") == "pass" else "fail"
    return report


def export_artwork(svg_path, out_dir, dpi, canvas_mm):
    out_dir = Path(out_dir)
    pdf_path = out_dir / "graphical_abstract.pdf"
    png_path = out_dir / "graphical_abstract.png"
    gray_path = out_dir / "preview_gray.png"
    pdf_attempts, pdf_backend = svg_to_pdf(svg_path, pdf_path)
    attempts = list(pdf_attempts)
    png_attempts = []
    png_backend = None
    if pdf_backend:
        png_attempts, png_backend = pdf_to_png(pdf_path, png_path, dpi)
    if not png_backend:
        fallback_attempts, png_backend = svg_to_png(svg_path, png_path, dpi, canvas_mm)
        png_attempts.extend(fallback_attempts)
    attempts.extend(png_attempts)
    if png_path.is_file():
        try:
            set_png_dpi(png_path, dpi)
            attempts.append(attempt_record("png_metadata", "pHYs", True, f"set {dpi} dpi"))
        except Exception as exc:
            attempts.append(attempt_record("png_metadata", "pHYs", False, str(exc)))
    gray_check = None
    gray_backend = None
    if png_path.is_file():
        gray_check, gray_backend = make_gray(png_path, pdf_path, gray_path, dpi)
        attempts.append(gray_check)
    pdf_report = inspect_pdf(pdf_path)
    png_report = inspect_png(png_path, dpi, canvas_mm)
    gray_report = inspect_png(gray_path, dpi, canvas_mm) if gray_path.is_file() else {"result": "fail", "exists": False, "problems": ["missing grayscale preview"]}
    report = {
        "requested_dpi": dpi,
        "canvas_mm": list(canvas_mm),
        "pdf_backend": pdf_backend,
        "png_backend": png_backend,
        "gray_backend": gray_backend,
        "attempts": attempts,
        "pdf": pdf_report,
        "png": png_report,
        "gray": gray_report,
        "chain": "SVG → PDF → PNG" if pdf_backend and png_backend != "cairosvg" else "SVG → PNG" if png_backend else "SVG only"
    }
    return pdf_path, png_path, gray_path, report
