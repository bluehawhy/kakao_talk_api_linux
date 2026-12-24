"""Tesseract profiles for dialog text and word coordinates."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import os
import re
from statistics import median
from app.runtime.ocr_policy import require_legacy_ocr
import subprocess
import time

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps


@dataclass(frozen=True)
class Word:
    text: str
    confidence: float
    x: int
    y: int
    width: int
    height: int

    def as_dict(self) -> dict:
        return {
            "text": self.text, "confidence": round(self.confidence, 1),
            "box": {"x": self.x, "y": self.y, "width": self.width, "height": self.height},
        }


def _read(image, *, language, psm, origin, scale, border, deadline, join_hangul=True):
    require_legacy_ocr()
    remaining = deadline - time.monotonic()
    if remaining <= 0.1:
        return None
    png = BytesIO()
    ImageOps.expand(image, border=border, fill=255).save(png, format="PNG")
    try:
        result = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", language, "--psm", str(psm),
             "--dpi", "300", "tsv"],
            input=png.getvalue(), capture_output=True, check=False,
            timeout=min(4.0, remaining), env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        )
    except subprocess.TimeoutExpired:
        return None
    if result.returncode:
        return None

    rows = {}
    for row in result.stdout.decode("utf-8", errors="replace").splitlines()[1:]:
        fields = row.split("\t", 11)
        if len(fields) != 12 or fields[0] != "5" or not fields[11].strip():
            continue
        try:
            x, y, width, height = map(int, fields[6:10])
            confidence = float(fields[10])
        except ValueError:
            continue
        if confidence < 0 or min(width, height) <= 0:
            continue
        rx = max(0, x - border)
        ry = max(0, y - border)
        right = min(image.width, x + width - border)
        bottom = min(image.height, y + height - border)
        if right <= rx or bottom <= ry:
            continue
        x0 = round(rx / scale[0])
        y0 = round(ry / scale[1])
        word = Word(fields[11].strip(), confidence, origin[0] + x0, origin[1] + y0,
                    max(1, round(right / scale[0]) - x0), max(1, round(bottom / scale[1]) - y0))
        rows.setdefault(tuple(fields[1:5]), []).append(word)
    return [_join_hangul_fragments(row) if join_hangul else row for row in rows.values()]


def _join_hangul_fragments(row):
    """Join Korean syllables that Tesseract emitted as separate words."""
    if len(row) < 2:
        return row
    joined = []
    for word in sorted(row, key=lambda item: item.x):
        if joined:
            previous = joined[-1]
            gap = word.x - (previous.x + previous.width)
            height = min(previous.height, word.height)
            previous_is_hangul = (
                1 <= len(previous.text) <= 10
                and all("가" <= char <= "힣" for char in previous.text)
            )
            fragments = (
                previous_is_hangul
                and len(word.text) == 1 and "가" <= word.text <= "힣"
            )
            # Continue joining a run of separate Hangul syllables instead of
            # stopping after the first pair (e.g. "카 카 오 계 정").
            if fragments and gap <= max(1, round(height * 0.34)):
                left = min(previous.x, word.x)
                top = min(previous.y, word.y)
                right = max(previous.x + previous.width, word.x + word.width)
                bottom = max(previous.y + previous.height, word.y + word.height)
                total_width = previous.width + word.width
                confidence = (
                    previous.confidence * previous.width + word.confidence * word.width
                ) / max(1, total_width)
                joined[-1] = Word(
                    previous.text + word.text, confidence, left, top,
                    right - left, bottom - top,
                )
                continue
        joined.append(word)
    return joined


def _letters(word):
    return sum(char.isalnum() for char in word.text)


def _quality(words):
    if not words:
        return 0.0
    weights = [max(1, _letters(word)) for word in words]
    average = sum(word.confidence * weight for word, weight in zip(words, weights)) / sum(weights)
    noise = sum(not _letters(word) for word in words)
    return average - 25 * noise / len(words)


def _page(psm, language, preprocessing, rows):
    words = [word for row in rows for word in row]
    average = sum(word.confidence for word in words) / len(words) if words else 0
    return {
        "psm": psm, "language": language, "preprocessing": preprocessing,
        "word_count": len(words), "words": [word.as_dict() for word in words],
        "text": _page_text(rows),
        "mean_confidence": round(average, 1), "quality_score": round(_quality(words), 1),
    }


def _page_text(rows):
    lines = []
    previous = None
    for row in rows:
        top = min(word.y for word in row)
        bottom = max(word.y + word.height for word in row)
        if previous and top - previous[0] > 0.75 * max(previous[1], bottom - top):
            lines.append("")
        lines.append(" ".join(word.text for word in row))
        previous = bottom, bottom - top
    return "\n".join(lines)


def _spans(projection, gap=0):
    spans = []
    for index, present in enumerate(projection):
        if not present:
            continue
        if spans and index - spans[-1][1] <= gap:
            spans[-1] = spans[-1][0], index + 1
        else:
            spans.append((index, index + 1))
    return spans


def _local_dark(gray, radius):
    background = gray.filter(ImageFilter.MaxFilter(radius)).filter(ImageFilter.MinFilter(radius))
    return ImageChops.subtract(background, gray)


def _text_mask(gray):
    """Keep character-sized marks for layout. The OCR pass still uses the original pixels."""
    # Pale UI labels (for example Kakao's gray text on a yellow panel) have
    # weaker local contrast than ordinary black-on-white document text.
    mask = _local_dark(gray, 11).point(lambda pixel: 255 if pixel >= 18 else 0)
    draw = ImageDraw.Draw(mask)
    for vertical, source in ((False, mask.copy()), (True, mask.transpose(Image.Transpose.TRANSPOSE))):
        data = source.tobytes()
        for row in range(source.height):
            pixels = data[row * source.width : (row + 1) * source.width]
            for run in re.finditer(rb"\xff{45,}", pixels):
                a, b = run.start(), run.end() - 1
                draw.line((row, a, row, b) if vertical else (a, row, b, row), fill=0)

    width, height = mask.size
    pending = bytearray(mask.tobytes())
    clean = Image.new("L", mask.size)
    draw = ImageDraw.Draw(clean)
    for start in range(len(pending)):
        if not pending[start]:
            continue
        queue = [start]
        pending[start] = 0
        component = []
        while queue:
            y, x = divmod(queue.pop(), width)
            component.append((x, y))
            for ny in range(max(0, y - 1), min(height, y + 2)):
                for nx in range(max(0, x - 1), min(width, x + 2)):
                    neighbor = ny * width + nx
                    if pending[neighbor]:
                        pending[neighbor] = 0
                        queue.append(neighbor)
        xs, ys = zip(*component)
        if len(component) >= 5 and 4 <= max(ys) - min(ys) <= 40 and max(xs) - min(xs) <= 65:
            draw.point(component, fill=255)
    return clean


def _line_regions(gray):
    width, height = gray.size
    # Leave a small margin inside the window frame.
    inset = min(6, width // 10, height // 10)
    interior = gray.crop((inset, inset, width - inset, height - inset))
    mask = _text_mask(interior)
    row_spans = _spans(mask.getprojection()[1], gap=1)
    regions = []
    for top, bottom in row_spans:
        row = mask.crop((0, top, mask.width, bottom))
        gap = max(16, min(28, bottom - top))
        for left, right in _spans(row.getprojection()[0], gap=gap):
            if right - left < 6:
                continue
            bounds = row.crop((left, 0, right, row.height)).getbbox()
            regions.append((
                max(0, left + inset - 6), max(0, top + bounds[1] + inset - 2),
                min(width, right + inset + 7), min(height, top + bounds[3] + inset + 3),
            ))
    return regions


def _colored_span(image):
    """Find a long colored run inside a line, such as a styled hyperlink."""
    red, green, blue = image.split()
    darkest = ImageChops.darker(red, ImageChops.darker(green, blue))
    lightest = ImageChops.lighter(red, ImageChops.lighter(green, blue))
    chroma = ImageChops.subtract(lightest, darkest)
    box = chroma.point(lambda pixel: 255 if pixel >= 28 else 0).getbbox()
    if not box:
        return None
    left, top, right, bottom = box
    if right - left < 36 or right - left > image.width * 0.9:
        return None
    # Use the strongest channel contrast in the colored run.
    bands = (red, green, blue)
    foreground = max(
        (ImageChops.subtract(a, b) for a in bands for b in bands if a is not b),
        key=lambda channel: sum(channel.crop(box).histogram()[36:]),
    )
    return (
        max(0, left - 5), max(0, top - 1),
        min(image.width, right + 3), min(image.height, bottom + 1),
    ), ImageOps.invert(foreground.point(lambda pixel: min(255, pixel * 2)))


def _url_word(words):
    text = "".join(word.text for word in words)
    if not re.fullmatch(r"https?://[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:[/?#][A-Za-z0-9/?#._~%:@!$&'()*+,;=\[\]-]*)?", text):
        return None
    x, y = min(word.x for word in words), min(word.y for word in words)
    right = max(word.x + word.width for word in words)
    bottom = max(word.y + word.height for word in words)
    return Word(text, min(word.confidence for word in words), x, y, right - x, bottom - y)


def _line_words(rgb, rect, *, origin, language, deadline):
    left, top, right, bottom = rect
    region = rgb.crop(rect)
    gray = region.convert("L")
    zoom = 4
    offset = origin[0] + left, origin[1] + top
    enlarged = gray.resize((gray.width * zoom, gray.height * zoom), Image.Resampling.LANCZOS)

    def read(image, position=offset, scale=zoom, psm=7):
        rows = _read(
            image, language=language, psm=psm, origin=position, scale=(scale, scale),
            border=20, deadline=deadline,
        )
        return [word for row in (rows or []) for word in row]

    original = read(enlarged)
    thirds = (gray.crop((0, 0, max(1, gray.width // 4), gray.height)),
              gray.crop((gray.width * 3 // 4, 0, gray.width, gray.height)))
    background = sum(median(edge.getdata()) for edge in thirds) / 2
    # Window title bars can have a medium-bright background with white text.
    red, green, blue = region.split()
    colored_background = median(ImageChops.subtract(blue, red).getdata()) > 25
    inverted = background < 155 or colored_background
    contrast = ImageOps.invert(enlarged) if inverted else enlarged
    contrast = ImageOps.invert(_local_dark(contrast, 15).point(lambda pixel: min(255, pixel * 2)))
    enhanced = read(contrast)

    # Build a second, locally thresholded image. This separates faint gray
    # labels from colored panels and white button surfaces without relying on
    # one global brightness threshold for the whole dialog.
    source = ImageOps.invert(gray) if inverted else gray
    local_ink = _local_dark(source, 11)
    thresholded = local_ink.point(lambda pixel: 0 if pixel >= 12 else 255)
    thresholded = thresholded.resize(
        (thresholded.width * zoom, thresholded.height * zoom), Image.Resampling.NEAREST,
    )
    binary = read(thresholded)

    candidates = [candidate for candidate in (original, enhanced, binary) if candidate]
    words = max(candidates, key=_quality) if candidates else []

    # Tesseract's raw-line mode can recover compact Korean labels that PSM 7
    # splits around icons or unusually wide spaces. Only spend the extra pass
    # when the first readings are weak, keeping the screen OCR time bounded.
    if words and _quality(words) < 68 and time.monotonic() < deadline - 0.25:
        raw_line = read(contrast, psm=13)
        if raw_line and _quality(raw_line) > _quality(words):
            words = raw_line
    if not words or not any(_letters(word) for word in words):
        return []
    if _quality(words) < 30 and len(words) < 2:
        return []
    if not inverted and any(word.text.startswith(("http", "//")) for word in words):
        row = rgb.crop((0, top, rgb.width, bottom))
        colored = _colored_span(row)
        if colored:
            box, chroma = colored
            a, b, c, d = box
            if a < right and c > left:
                span = chroma.crop(box).resize(((c - a) * 2, (d - b) * 2), Image.Resampling.LANCZOS)
                url = _url_word(read(span, position=(origin[0] + a, offset[1] + b), scale=2))
                if url:
                    x1, x2 = origin[0] + a, origin[0] + c
                    words = [word for word in words if not x1 <= word.x + word.width / 2 <= x2] + [url]
                    words.sort(key=lambda word: word.x)
    return words


def _button_band_words(rgb, *, origin, languages, deadline):
    """Read the installer control row separately, including localized labels."""
    width, height = rgb.size
    # Windows installer buttons sit in a footer spanning the bottom of the
    # dialog. A dedicated enlarged pass avoids losing their small labels when
    # whole-window OCR favors the larger explanatory text.
    top = max(0, round(height * 0.68))
    band = ImageOps.autocontrast(rgb.crop((0, top, width, height)).convert("L"))
    zoom = 5
    enlarged = band.resize((band.width * zoom, band.height * zoom), Image.Resampling.LANCZOS)
    ink = _local_dark(band, 11)
    thresholded = ink.point(lambda pixel: 0 if pixel >= 12 else 255)
    thresholded = thresholded.resize(
        (thresholded.width * zoom, thresholded.height * zoom), Image.Resampling.NEAREST,
    )
    candidates = []
    # A Korean-only profile avoids turning a short label like "다음" into
    # unrelated Latin marks. Keep the mixed and English profiles as fallbacks
    # for installer releases that show English controls.
    profiles = list(dict.fromkeys(("kor", *languages, "kor+eng", "eng")))
    for image in (enlarged, thresholded):
        for language in profiles:
            for psm in (7, 11, 13):
                if time.monotonic() >= deadline - 0.1:
                    break
                rows = _read(
                    image, language=language, psm=psm,
                    origin=(origin[0], origin[1] + top), scale=(zoom, zoom),
                    border=24, deadline=deadline,
                )
                words = [word for row in (rows or []) for word in row]
                # Keep actual button labels only; footer noise should not alter
                # the dialog's reading order or its final-line button check.
                for word in words:
                    normalized = re.sub(r"[^0-9a-z가-힣]", "", word.text.casefold())
                    if normalized in {
                        "다음", "취소", "뒤로", "설치", "마침", "동의함",
                        "next", "cancel", "back", "install", "finish", "ok",
                    }:
                        candidates.append(word)
            if time.monotonic() >= deadline - 0.1:
                break
        if time.monotonic() >= deadline - 0.1:
            break
    if not candidates:
        return []
    # Prefer the clearer result when both layout modes or language profiles
    # see the same control; leave distinct controls (다음, 취소) intact.
    selected = []
    for word in sorted(candidates, key=lambda item: item.confidence, reverse=True):
        normalized = re.sub(r"[^0-9a-z가-힣]", "", word.text.casefold())
        duplicate = any(
            re.sub(r"[^0-9a-z가-힣]", "", prior.text.casefold()) == normalized
            and abs(prior.x - word.x) <= max(prior.width, word.width)
            and abs(prior.y - word.y) <= max(prior.height, word.height)
            for prior in selected
        )
        if not duplicate:
            selected.append(word)
    return selected


def _kakao_login_words(rgb, *, origin, deadline):
    """Read the fixed Kakao login form in small, icon-free regions."""
    width, height = rgb.size
    # The login client keeps a portrait layout. Separate text from the logo,
    # QR icon, checkbox, and footer divider so those marks cannot become text.
    zones = (
        ("TALK", (0.36, 0.18, 0.64, 0.25), "eng"),
        ("account", (0.19, 0.355, 0.81, 0.415), "kor"),
        ("password", (0.19, 0.425, 0.81, 0.475), "kor"),
        ("login", (0.19, 0.485, 0.81, 0.545), "kor"),
        ("or", (0.34, 0.565, 0.66, 0.615), "kor"),
        ("qr", (0.43, 0.625, 0.77, 0.685), "kor"),
        ("auto", (0.255, 0.695, 0.43, 0.755), "kor"),
        ("account_link", (0.235, 0.895, 0.49, 0.945), "kor"),
        ("password_link", (0.515, 0.895, 0.78, 0.945), "kor"),
    )
    found = []
    for _name, fraction, language in zones:
        if time.monotonic() >= deadline - 0.1:
            break
        left, top, right, bottom = fraction
        rect = (
            round(width * left), round(height * top),
            round(width * right), round(height * bottom),
        )
        crop = rgb.crop(rect).convert("L")
        zoom = 5
        enlarged = crop.resize(
            (max(1, crop.width * zoom), max(1, crop.height * zoom)),
            Image.Resampling.LANCZOS,
        )
        # Morphological local contrast makes faint placeholder text visible
        # on both Kakao's yellow panel and the white form controls.
        ink = _local_dark(crop, 11)
        thresholded = ink.point(lambda pixel: 0 if pixel >= 10 else 255).resize(
            (max(1, crop.width * zoom), max(1, crop.height * zoom)),
            Image.Resampling.NEAREST,
        )
        candidates = []
        for processed in (enlarged, thresholded):
            rows = _read(
                processed, language=language, psm=7,
                origin=(origin[0] + rect[0], origin[1] + rect[1]),
                scale=(zoom, zoom), border=20, deadline=deadline,
            )
            words = [word for row in (rows or []) for word in row]
            if words:
                candidates.append(words)
        if candidates:
            selected = max(candidates, key=_quality)
            if _name == "account":
                # This fixed placeholder is the same on every login screen;
                # the thin Korean "카" glyph is often mistaken for "바".
                selected = [
                    Word(
                        "카카오계정" + word.text[len("바카오계정"):],
                        word.confidence, word.x, word.y, word.width, word.height,
                    ) if word.text.startswith("바카오계정") else word
                    for word in selected
                ]
            found.extend(selected)
    return found


def _kakao_login_label_score(text):
    compact = re.sub(r"[^0-9a-z가-힣]", "", text.casefold())
    labels = (
        "카카오계정", "이메일", "전화번호", "비밀번호", "로그인", "또는",
        "qr코드로그인", "자동로그인", "카카오계정찾기", "비밀번호재설정", "talk",
    )
    return sum(label in compact for label in labels)


def _kakao_yellow_ratio(rgb):
    """Estimate whether a Kakao window is on its yellow login surface."""
    pixels = rgb.convert("RGB").load()
    total = yellow = 0
    for y in range(0, rgb.height, 4):
        for x in range(0, rgb.width, 4):
            red, green, blue = pixels[x, y]
            total += 1
            if red >= 190 and green >= 150 and blue <= 110 and red - blue >= 90:
                yellow += 1
    return yellow / max(1, total)



def _is_kakao_client_window(title: str) -> bool:
    title = title.casefold()
    return (
        any(name in title for name in ("kakao", "카카오"))
        and "setup" not in title and "설치" not in title
    )


def _is_kakao_friends_screen(title, pages):
    """Detect the friends view using its characteristic section headings."""
    if not _is_kakao_client_window(title):
        return False
    text = re.sub(
        r"[^0-9a-z가-힣]", "",
        " ".join(str(page.get("text", "")) for page in pages).casefold(),
    )
    if _kakao_login_label_score(text) >= 3:
        return False
    return "친구" in text and any(
        marker in text for marker in ("업데이트", "엄데이트", "생일인", "즐겨찾는")
    )


def _kakao_friends_words(rgb, *, origin, language, deadline):
    """Read the Kakao friends view with enlarged, icon-clean text regions."""
    width, height = rgb.size
    # Screenshots include a large black desktop around the centered Kakao
    # window. Find the light window body first; fixed fractions of the entire
    # screenshot put the crop in the desktop on wide VNC captures.
    bright = rgb.convert("RGB")
    column_counts = [0] * width
    pixels = bright.load()
    for x in range(width):
        column_counts[x] = sum(
            1 for y in range(height)
            if min(pixels[x, y]) >= 180
        )
    column_spans = [span for span in _spans(
        [count >= max(12, round(height * 0.18)) for count in column_counts], gap=3
    ) if span[1] - span[0] >= width * 0.12]
    if column_spans:
        window_left, window_right = max(column_spans, key=lambda span: span[1] - span[0])
        row_counts = [sum(
            1 for x in range(window_left, window_right)
            if min(pixels[x, y]) >= 180
        ) for y in range(height)]
        row_spans = [span for span in _spans(
            [count >= max(12, round((window_right - window_left) * 0.30)) for count in row_counts], gap=3
        ) if span[1] - span[0] >= height * 0.25]
    else:
        window_left, window_right = 0, width
        row_spans = []
    if row_spans:
        window_top, window_bottom = max(row_spans, key=lambda span: span[1] - span[0])
    else:
        window_top, window_bottom = 0, height
    window_width = window_right - window_left
    # Kakao's friends pane starts just to the right of its fixed icon rail.
    left = min(window_right - 1, window_left + round(window_width * 0.17))
    top = window_top
    content_rgb = rgb.crop((left, top, window_right, window_bottom))
    # Avatars and toolbar icons were being classified as text (for example,
    # a profile photo became "0" and the friend name "eun" became "600").
    # Clear only the avatar rail and top-right toolbar icons; keep the search
    # field, friend labels, and the bottom advertisement intact.
    mask = ImageDraw.Draw(content_rgb)
    pane_width = content_rgb.width
    avatar_left = round(pane_width * 0.02)
    avatar_right = round(pane_width * 0.18)
    avatar_top = round(content_rgb.height * 0.22)
    avatar_bottom = round(content_rgb.height * 0.88)
    mask.rectangle((avatar_left, avatar_top, avatar_right, avatar_bottom), fill="white")
    toolbar_left = round(pane_width * 0.72)
    toolbar_top = round(content_rgb.height * 0.015)
    toolbar_bottom = round(content_rgb.height * 0.12)
    mask.rectangle((toolbar_left, toolbar_top, content_rgb.width, toolbar_bottom), fill="white")

    content = content_rgb.convert("L")
    # The friends list uses small, pale UI text. Upscale to a consistent
    # character size before recognition, then compare normal and locally
    # thresholded images instead of trusting one full-window pass.
    zoom = min(4.0, max(2.0, 1600 / content.height))
    enlarged = content.resize(
        (round(content.width * zoom), round(content.height * zoom)),
        Image.Resampling.LANCZOS,
    )
    contrasted = ImageOps.autocontrast(enlarged)
    local_ink = _local_dark(content, 15)
    thresholded = local_ink.point(lambda pixel: 0 if pixel >= 13 else 255).resize(
        (round(content.width * zoom), round(content.height * zoom)),
        Image.Resampling.NEAREST,
    )
    candidates = []
    pass_deadline = min(deadline, time.monotonic() + 4.5)
    for processed in (contrasted, thresholded):
        for psm in (11, 6):
            result = _read(
                processed, language=language, psm=psm,
                origin=(origin[0] + left, origin[1] + top),
                scale=(zoom, zoom), border=24, deadline=pass_deadline,
            )
            words = [word for row in (result or []) for word in row if _letters(word)]
            if words:
                candidates.append(words)
            if time.monotonic() >= pass_deadline - 0.1:
                break
        if time.monotonic() >= pass_deadline - 0.1:
            break

    # Recognize isolated rows at higher resolution as a second candidate. This
    # keeps neighboring avatars, dividers, and the narrow search controls from
    # confusing the main text pass.
    if time.monotonic() < deadline - 0.5:
        regions = _line_regions(content)
        if 1 <= len(regions) <= 20:
            line_deadline = min(deadline, time.monotonic() + 5.0)
            line_words = []
            for rect in regions:
                if time.monotonic() >= line_deadline - 0.1:
                    break
                line_words.extend(_line_words(
                    content_rgb, rect,
                    origin=(origin[0] + left, origin[1] + top),
                    language=language, deadline=line_deadline,
                ))
            if line_words:
                candidates.append(line_words)
    if not candidates:
        return []

    def candidate_score(words):
        text = re.sub(r"[^0-9a-z가-힣]", "", " ".join(word.text for word in words).casefold())
        markers = (
            "친구", "이름검색", "통합검색", "생일인친구", "친구의생일",
            "선물하기", "즐겨찾는친구", "관리소", "롯데면세점",
        )
        coverage = sum(marker in text for marker in markers)
        chars = sum(_letters(word) for word in words)
        return _quality(words) + 3.5 * coverage + min(chars, 120) * 0.04

    rows = _reading_order(max(candidates, key=candidate_score))

    # Correct only fixed interface labels; leave user and friend names untouched.
    corrections = {
        "엄데이트한친구": "업데이트한 친구",
        "업데이트한친구": "업데이트한 친구",
        "생일인친구": "생일인 친구",
        "즐겨찾는친구": "즐겨찾는 친구",
        "넌물하기": "선물하기",
        "선물하기": "선물하기",
        "이름검색통합검색": "이름 검색 통합검색",
    }
    for row in rows:
        compact = re.sub(r"[^0-9a-z가-힣]", "", "".join(word.text for word in row).casefold())
        for source, replacement in corrections.items():
            if compact.startswith(source):
                first = row[0]
                count = " ".join(word.text for word in row if word.text.isdigit())
                corrected = f"{replacement} {count}" if count else replacement
                row[:] = [Word(
                    corrected, first.confidence, first.x, first.y,
                    max(word.x + word.width for word in row) - first.x,
                    max(word.y + word.height for word in row) - first.y,
                )]
                break
    return rows


def _reading_order(words):
    """Group words at the same height and read each row from left to right."""
    rows = []
    for word in sorted(words, key=lambda item: item.y + item.height / 2):
        center = word.y + word.height / 2
        if rows:
            previous = rows[-1]
            anchor = median(item.y + item.height / 2 for item in previous)
            typical_height = median(item.height for item in previous)
            if abs(center - anchor) <= max(3, min(word.height, typical_height) * 0.55):
                previous.append(word)
                continue
        rows.append([word])
    return [sorted(row, key=lambda word: word.x) for row in rows]


def _remove_title_icons(rows, title, window_top):
    title_words = title.casefold().split()
    if not rows or not title_words or min(word.y for word in rows[0]) - window_top > 28:
        return rows
    first = rows[0]
    texts = [word.text.casefold() for word in first]
    for start in range(len(first) - len(title_words) + 1):
        end = start + len(title_words)
        if texts[start:end] != title_words:
            continue
        gap = max(20, median(word.height for word in first[start:end]) * 1.5)
        start_is_separate = start == 0 or first[start].x - first[start - 1].x - first[start - 1].width >= gap
        end_is_separate = end == len(first) or first[end].x - first[end - 1].x - first[end - 1].width >= gap
        if start_is_separate and end_is_separate:
            return [first[start:end], *rows[1:]]
    return rows


def recognize_dialog(rgb, *, origin, language, window_title=""):
    """Return line and full-window results under one time budget."""
    deadline = time.monotonic() + 19
    gray = rgb.convert("L")
    zoom = min(3.0, max(1.0, 900 / gray.height))
    resized = gray.resize((round(gray.width * zoom), round(gray.height * zoom)), Image.Resampling.LANCZOS)
    scale = resized.width / gray.width, resized.height / gray.height
    baseline = ImageOps.autocontrast(resized)
    baseline_deadline = min(deadline, time.monotonic() + 7)
    pages = []
    for psm in (6, 11, 12):
        rows = _read(baseline, language=language, psm=psm, origin=origin,
                     scale=scale, border=20, deadline=baseline_deadline)
        if rows is not None:
            pages.append(_page(psm, language, "gray", rows))

    if not pages:
        raise ValueError("no Tesseract profile completed")
    title = window_title.casefold()
    kakao_window = _is_kakao_client_window(title)
    kakao_screen_text = " ".join(
        str(page.get("text", "")) for page in pages if isinstance(page, dict)
    )
    compact_kakao_text = re.sub(r"[^0-9a-z가-힣]", "", kakao_screen_text.casefold())
    main_screen_markers = (
        "친구", "채팅", "업데이트한친구", "생일인친구", "친구의생일",
    )
    has_main_screen_content = any(marker in compact_kakao_text for marker in main_screen_markers)
    kakao_login_window = (
        kakao_window
        and not has_main_screen_content
        and "비밀번호" in compact_kakao_text
        and "로그인" in compact_kakao_text
    )
    button_languages = (
        ("kor+eng",) if ("kakao" in title or "카카오" in title) and not kakao_window else ()
    )
    button_words = _button_band_words(
        rgb, origin=origin, languages=button_languages,
        deadline=min(deadline, time.monotonic() + 4.5),
    )
    if button_words:
        # Merge the localized footer labels into each full-window profile so
        # callers that select a profile by PSM still see the detected buttons.
        for page in pages:
            existing = [
                Word(
                    str(item["text"]), float(item["confidence"]),
                    int(item["box"]["x"]), int(item["box"]["y"]),
                    int(item["box"]["width"]), int(item["box"]["height"]),
                )
                for item in page["words"]
            ]
            combined = list(existing)
            for word in button_words:
                duplicate = any(
                    prior.text.casefold() == word.text.casefold()
                    and abs(prior.x - word.x) <= max(prior.width, word.width)
                    and abs(prior.y - word.y) <= max(prior.height, word.height)
                    for prior in combined
                )
                if not duplicate:
                    combined.append(word)
            page_rows = _reading_order(combined)
            page.update(_page(page["psm"], page["language"], page["preprocessing"], page_rows))
    best = max(pages, key=lambda page: page["quality_score"])
    if kakao_login_window and time.monotonic() < deadline - 0.1:
        login_words = _kakao_login_words(rgb, origin=origin, deadline=deadline)
        if login_words:
            login_page = _page(7, language, "kakao-login-fields", _reading_order(login_words))
            pages.append(login_page)
            if _kakao_login_label_score(login_page["text"]) > _kakao_login_label_score(best["text"]):
                best = login_page
    # Baseline OCR can miss every Korean word on the compact friends window,
    # so requiring it to recognize "친구" first prevents this recovery pass.
    # The large yellow area distinguishes Kakao's login form visually.
    if (
        kakao_window and not kakao_login_window
        and _kakao_yellow_ratio(rgb) < 0.08
        and time.monotonic() < deadline - 0.1
    ):
        friends_rows = _kakao_friends_words(
            rgb, origin=origin, language=language, deadline=deadline,
        )
        if friends_rows:
            friends_page = _page(7, language, "kakao-friends-list", friends_rows)
            pages.insert(0, friends_page)
            return pages, friends_page, scale
    # Large Kakao login windows still need line OCR because their pale form
    # labels are easy to lose in the full-window pass. Find the line boxes on
    # a smaller copy, then OCR the corresponding original-resolution crops.
    if (gray.width * gray.height > 1_000_000 and not kakao_login_window) or time.monotonic() >= deadline:
        return pages, best, scale
    detection_scale = min(1.0, 1000 / max(gray.size))
    detection = (
        gray if detection_scale == 1.0 else gray.resize(
            (round(gray.width * detection_scale), round(gray.height * detection_scale)),
            Image.Resampling.LANCZOS,
        )
    )
    regions = _line_regions(detection)
    if detection_scale < 1.0:
        regions = [tuple(round(value / detection_scale) for value in rect) for rect in regions]
    if not 1 <= len(regions) <= 22:
        return pages, best, scale
    words = []
    for rect in regions:
        if time.monotonic() >= deadline - 0.1:
            return pages, best, scale
        line_language = "kor" if kakao_login_window else language
        words.extend(_line_words(rgb, rect, origin=origin, language=line_language, deadline=deadline))
    rows = _remove_title_icons(_reading_order(words), window_title, origin[1])
    line_page = _page(7, language, "lines", rows)
    baseline_chars = max(sum(char.isalnum() for char in page["text"]) for page in pages)
    pages.append(line_page)
    line_chars = sum(char.isalnum() for char in line_page["text"])
    if kakao_login_window and words:
        normalized_line = re.sub(r"[^0-9a-z가-힣]", "", line_page["text"].casefold())
        normalized_best = re.sub(r"[^0-9a-z가-힣]", "", best["text"].casefold())
        login_labels = (
            "카카오계정", "이메일또는전화번호", "비밀번호", "로그인",
            "qr코드로그인", "자동로그인", "카카오계정찾기", "비밀번호재설정",
        )
        line_label_count = sum(label in normalized_line for label in login_labels)
        best_label_count = sum(label in normalized_best for label in login_labels)
        if _kakao_login_label_score(line_page["text"]) > _kakao_login_label_score(best["text"]):
            best = line_page
        elif line_label_count >= 2 and line_label_count >= best_label_count:
            best = line_page
    elif words and line_chars >= baseline_chars * 0.82 and line_page["quality_score"] >= best["quality_score"] - 2:
        best = line_page
    return pages, best, scale
