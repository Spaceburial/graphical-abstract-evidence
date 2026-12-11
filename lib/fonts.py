from dataclasses import dataclass
import re
import shutil
import subprocess
import unicodedata


@dataclass
class FontChoice:
    family: str
    file: str
    requested: str | None
    substituted: bool
    reason: str
    missing_glyphs: list | None = None
    coverage_checked: bool = False


def contains_cjk(text):
    return any("\u3400" <= char <= "\u9fff" or "\uf900" <= char <= "\ufaff" for char in str(text or ""))


def fc_match(request):
    if not shutil.which("fc-match"):
        return None
    try:
        result = subprocess.run(
            ["fc-match", "-f", "%{family}\n%{file}\n", request],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=15,
            check=False,
        )
        lines = result.stdout.decode("utf-8", "replace").splitlines()
        if result.returncode == 0 and len(lines) >= 2 and lines[1].strip():
            return {"family": lines[0].split(",")[0].strip(), "file": lines[1].strip()}
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def glyph_coverage(font_file, text):
    codepoints = {ord(char) for char in str(text) if not char.isspace() and ord(char) >= 32}
    if not font_file or not codepoints:
        return False, []
    try:
        from fontTools.ttLib import TTCollection, TTFont
        if font_file.lower().endswith((".ttc", ".otc")):
            with TTCollection(font_file, lazy=True) as collection:
                covered = set()
                for font in collection.fonts:
                    covered.update(font.getBestCmap() or {})
        else:
            with TTFont(font_file, lazy=True) as font:
                covered = set(font.getBestCmap() or {})
        return True, sorted(chr(point) for point in codepoints - covered)
    except Exception:
        return False, []


def resolve_font(content_text="", requested=None):
    candidates = []
    if requested:
        candidates.append(requested)
    if contains_cjk(content_text):
        candidates.extend(["Noto Sans CJK SC", "Droid Sans Fallback", "WenQuanYi Zen Hei"])
    candidates.extend(["Liberation Sans", "DejaVu Sans", "Arial"])
    seen = set()
    matches = []
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        match = fc_match(candidate)
        if match and match not in matches:
            checked, missing = glyph_coverage(match["file"], content_text)
            matches.append({**match, "coverage_checked": checked, "missing_glyphs": missing})
    if not matches:
        return FontChoice("sans-serif", "", requested, bool(requested), "fontconfig unavailable; SVG generic family fallback", None, False)
    usable = [match for match in matches if match["coverage_checked"] and not match["missing_glyphs"]]
    selected = usable[0] if usable else matches[0]
    substituted = bool(usable and selected is not matches[0])
    reason = "resolved installed font with requested glyph coverage"
    if substituted:
        reason = "selected a fallback because earlier candidates lacked required glyphs"
    if requested:
        wanted = re.sub(r"[^a-z0-9]", "", requested.lower())
        actual = re.sub(r"[^a-z0-9]", "", selected["family"].lower())
        if wanted and wanted not in actual and actual not in wanted:
            substituted = True
            reason = f"requested family {requested!r} resolved to {selected['family']!r}; coverage/substitution recorded"
    return FontChoice(selected["family"], selected["file"], requested, substituted, reason, selected["missing_glyphs"], selected["coverage_checked"])


class TextMeasurer:
    def __init__(self, font_choice):
        self.choice = font_choice
        self.pil_font = None
        if font_choice.file:
            try:
                from PIL import ImageFont
                self.pil_font = ImageFont.truetype(font_choice.file, 96)
            except Exception:
                self.pil_font = None

    def width(self, text, size):
        text = str(text)
        if self.pil_font is not None:
            try:
                return float(self.pil_font.getlength(text)) * size / 96.0
            except Exception:
                pass
        width = 0.0
        for char in text:
            if char.isspace():
                width += 0.30
            elif unicodedata.east_asian_width(char) in {"W", "F"}:
                width += 1.0
            elif char.isupper():
                width += 0.65
            elif char.isdigit():
                width += 0.56
            else:
                width += 0.52
        return width * size

    def _tokens(self, paragraph):
        return re.findall(r"\s+|[A-Za-z0-9_./%+\-]+|.", paragraph, flags=re.DOTALL)

    def wrap(self, text, size, max_width):
        lines = []
        for paragraph in str(text or "").splitlines() or [""]:
            current = ""
            for token in self._tokens(paragraph):
                if not current and token.isspace():
                    continue
                candidate = current + token
                if current and self.width(candidate.rstrip(), size) > max_width:
                    lines.append(current.rstrip())
                    current = token.lstrip()
                else:
                    current = candidate
                if self.width(current, size) > max_width:
                    fragment = ""
                    for char in current:
                        if fragment and self.width(fragment + char, size) > max_width:
                            lines.append(fragment)
                            fragment = char
                        else:
                            fragment += char
                    current = fragment
            lines.append(current.rstrip())
        return lines or [""]

    def fit(self, text, width, height, preferred=8.0, minimum=7.0, max_lines=3, align_line_height=1.22):
        size = float(preferred)
        lines = self.wrap(text, size, width)
        while (len(lines) > max_lines or len(lines) * size * align_line_height > height) and size > minimum + 0.001:
            size = max(minimum, size - 0.2)
            lines = self.wrap(text, size, width)
        overflow = len(lines) > max_lines or len(lines) * size * align_line_height > height + 0.05
        actual_width = max((self.width(line, size) for line in lines), default=0)
        return {
            "lines": lines,
            "font_size": round(size, 2),
            "width": actual_width,
            "height": len(lines) * size * align_line_height,
            "overflow": overflow,
        }
