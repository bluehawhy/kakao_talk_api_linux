"""Find visible light-theme text bubbles, never use OCR as a chat identity."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import hmac
import json
import math
import re
import secrets
import time

from PIL import Image, ImageOps

from app.ocr.screen_ocr import _read, _reading_order


MAX_BUBBLES = 16
MAX_AREA = 800_000
MIN_WIDTH, MIN_HEIGHT = 120, 80
MAX_WIDTH, MAX_HEIGHT = 1200, 1000
TOKEN_LIMIT = 1600
TOKEN_TTL = 300


@dataclass(frozen=True)
class Bubble:
    side: str
    rect: tuple[int, int, int, int]


def _bubble_boxes(image, *, scrolling=False, history=False, visible_only=False, details=None):
    """Find connected white/yellow shapes by joining adjacent pixel runs.

    Kakao's default blue-gray conversation background is intentionally not
    white/yellow. Don't guess unsupported palettes from whole-window OCR.
    """
    width, height = image.size
    pixels = image.convert("RGB").tobytes()
    mask = bytearray(width * height)
    for i, (r, g, b) in enumerate(zip(pixels[0::3], pixels[1::3], pixels[2::3])):
        if min(r, g, b) >= 210 and max(r, g, b) - min(r, g, b) <= 24:
            mask[i] = 1
        elif r >= 226 and g >= 176 and g <= r + 5 and b <= 176 and g - b >= 40:
            mask[i] = 2

    parent, boxes = [], []
    previous = []

    def root(i):
        while i != parent[i]:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for y in range(height):
        current = []
        for span in re.finditer(rb"\x01{4,}|\x02{4,}", mask[y * width:(y + 1) * width]):
            left, right = span.span()
            color = mask[y * width + left]
            node = len(parent)
            parent.append(node)
            boxes.append((left, y, right, y + 1, right - left, color))
            current.append((left, right, color, node))
        j = 0
        for left, right, color, node in current:
            while j < len(previous) and previous[j][1] <= left:
                j += 1
            for k in range(j, len(previous)):
                a, b, old_color, old_node = previous[k]
                if a >= right:
                    break
                if old_color == color:
                    parent[root(old_node)] = root(node)
        previous = current

    components = {}
    for index, (x1, y1, x2, y2, area, color) in enumerate(boxes):
        label = root(index)
        if label in components:
            a, b, c, d, count, _ = components[label]
            x1, y1, x2, y2, area = min(a, x1), min(b, y1), max(c, x2), max(d, y2), count + area
        components[label] = (x1, y1, x2, y2, area, color)
    result, incomplete, excluded = [], False, 0
    clipped_top_outgoing=[]
    for left, top, right, bottom, area, color in components.values():
        w, h = right - left, bottom - top
        if history:
            # In a verified conversation panel a short Korean reply may be
            # nearly square; distinguish it from the avatar by the avatar rail.
            if color == 1 and left < min(38, width * .095):
                continue
            if not (18 <= w <= width * .93 and 15 <= h <= height):
                continue
            if area < w * h * .60:
                continue
        else:
            if not (24 <= w <= width * .86 and 15 <= h <= min(250, height * .7)):
                continue
            # Rounded profile circles/icons can have a similar color and fill.
            if area < w * h * .68 or (w < 42 and w < h * 1.2):
                continue
        if (color == 1 and left > width * .44) or (color == 2 and right < width * .56):
            continue
        if visible_only:
            # A text-colored center badge or a full-width notice is not a
            # message direction. Admit only shapes anchored in their own lane.
            left_lane=min(112,width*.25)
            right_lane=width-min(112,width*.25)
            inbound=(color==1 and left<=left_lane and right<width-8)
            outbound=(color==2 and right>=right_lane and left>8)
            if not (inbound or outbound):
                excluded+=1
                continue
        # A partial bubble at the top is normal when scrolled to the bottom.
        # A partial bubble at the bottom/side could hide a newer message.
        if left <= 1 or right >= width - 1 or bottom >= height - 1:
            # During upward scrolling, a clipped bottom bubble is expected.
            # It is accepted only when the next complete viewport overlaps.
            if not (scrolling and bottom >= height - 1 and left > 1 and right < width - 1):
                incomplete = True
            continue
        if top > 1:
            result.append(Bubble("left" if color == 1 else "right", (left, top, right, bottom)))
        elif visible_only:
            incomplete = True  # Explicitly report any clipped candidate in a viewport read.
            # A long, anchored outgoing yellow bubble can begin above the
            # conservative history crop even though much of it is visible.
            # Expose only its shape as a diagnostic placeholder. Do not add
            # it to boxes: no OCR/native body extraction or send evidence.
            if history and color==2 and w>=width*.30 and h>=60:
                clipped_top_outgoing.append((left,top,right,bottom))
    result.sort(key=lambda bubble: (bubble.rect[1], bubble.rect[0]))
    limit=32 if history else MAX_BUBBLES
    if details is not None:
        details.update(found=len(result),clipped=incomplete,unanchored=excluded,
                       clipped_top_outgoing=tuple(sorted(clipped_top_outgoing)))
    return result[-limit:], incomplete or len(result) > limit


def read_bubbles(image: Image.Image, *, origin=(0, 0), language="kor+eng"):
    """Bounded, in-memory OCR: separate multiline bubbles from names and times."""
    if not (MIN_WIDTH <= image.width <= MAX_WIDTH and MIN_HEIGHT <= image.height <= MAX_HEIGHT
            and image.width * image.height <= MAX_AREA):
        raise ValueError("invalid_region")
    boxes, incomplete = _bubble_boxes(image)
    output = []
    deadline = time.monotonic() + 8.0
    for bubble in boxes:
        if time.monotonic() >= deadline - .1:
            incomplete = True
            break
        left, top, right, bottom = bubble.rect
        width, height = right - left, bottom - top
        abs_x, abs_y = origin[0] + left, origin[1] + top
        # Skip antialiasing and the extreme rounded edges. Bubble boxes, not
        # x/y ordering of individual OCR words, determine message boundaries.
        crop = image.crop((left + 3, top + 3, right - 3, bottom - 3)).convert("L")
        crop = ImageOps.autocontrast(crop, cutoff=1).resize(
            (crop.width * 3, crop.height * 3), Image.Resampling.LANCZOS,
        )
        rows = _read(crop, language=language, psm=6, origin=(abs_x + 3, abs_y + 3),
                     scale=(3, 3), border=16, deadline=deadline)
        if not rows:
            incomplete = True
            continue
        words = [word for row in rows for word in row]
        score = sum(word.confidence for word in words) / len(words)
        text = "\n".join(" ".join(word.text for word in row) for row in _reading_order(words))
        if not math.isfinite(score) or score < 60 or len(text) > 4000 or not any(c.isalnum() for c in text):
            incomplete = True
            continue
        output.append({"text": text, "confidence": round(score, 1), "side": bubble.side,
                       "box": {"x": abs_x, "y": abs_y, "width": width, "height": height}})
    return output, not incomplete and bool(output)


def detect_append(previous: list[str], current: list[str]):
    if not current:
        return "uncertain", 0
    if previous == current:
        return "unchanged", 0
    overlap = [k for k in range(1, min(len(previous), len(current)) + 1)
               if previous[-k:] == current[:k]]
    if len(overlap) != 1:
        return "uncertain", 0
    common, = overlap
    if common < 2 or common == len(current) or len(set(current[:common])) < 2:
        return "uncertain", 0
    # If the same anchor exists further up the previous frame, an apparent
    # append may instead be older messages revealed by scrolling.
    for i in range(len(previous) - common):
        if previous[i:i + common] == current[:common]:
            return "uncertain", 0
    return "appended", common


class Observations:
    """Signed, short-lived visible sequences; no body or screenshot on disk."""
    def __init__(self, *, clock=time.time):
        self.clock = clock
        self._secret = secrets.token_bytes(32)

    def _digest(self, *values):
        packed = json.dumps(values, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode()
        return hmac.new(self._secret, packed, hashlib.sha256).hexdigest()[:32]

    def _previous(self, token, scope):
        try:
            if (len(token) > TOKEN_LIMIT
                    or not re.fullmatch(r"[a-zA-Z0-9_-]+\.[a-f0-9]{32}", token)):
                return None
            payload, signature = token.split(".")
            if not hmac.compare_digest(signature, self._digest("token", payload)):
                return None
            expires, previous_scope, keys = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
            if expires <= self.clock() or previous_scope != scope:
                return None
            return keys
        except (TypeError, ValueError):
            return None

    def frame(self, *, viewer_key, context, candidates, complete, previous=None):
        if not complete:
            return {"state": "uncertain", "candidates": candidates, "new_candidates": [],
                    "observation": None, "click_performed": False}
        scope = self._digest("scope", viewer_key, context)
        keys = [self._digest("bubble", scope, item["side"], item["text"]) for item in candidates]
        old_keys = self._previous(previous, scope) if previous else None
        if previous is None:
            state, index = "baseline", 0
        elif old_keys is None:
            state, index = "uncertain", 0
        else:
            state, index = detect_append(old_keys, keys)
        expires = int(self.clock()) + TOKEN_TTL
        payload = base64.urlsafe_b64encode(json.dumps([expires, scope, keys]).encode()).decode().rstrip("=")
        checkpoint = payload + "." + self._digest("token", payload)
        return {"state": state, "candidates": candidates,
                "new_candidates": candidates[index:] if state == "appended" else [],
                "observation": checkpoint, "click_performed": False}
