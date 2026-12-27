"""Local comparison of one already-reviewed draft. No text or action receipts."""
from io import BytesIO
import subprocess
import unicodedata

from PIL import Image, ImageOps


def compare_draft(image, expected):
    """Compare the full visible Edit only. OCR never establishes an empty draft."""
    if not expected or not expected.strip() or len(expected) > 512:
        return "unverified"
    w, h = image.size
    if not (60 <= w <= 4096 and 16 <= h <= 1024) or w*h > 1_000_000:
        return "unverified"
    try:
        gray = image.convert("L")
        if gray.getextrema()[0] >= 120:
            return "no_ink"
        crop = ImageOps.expand(gray.resize((w*2,h*2),Image.Resampling.LANCZOS),border=12,fill=255)
        data = BytesIO()
        crop.save(data, format="PNG")
        # Never restrict the alphabet to the expected characters or pass the
        # message as an argument. Keep spaces, punctuation and line breaks.
        lang = "eng" if expected.isascii() else "kor+eng"
        proc = subprocess.run(["tesseract","stdin","stdout","-l",lang,"--psm","6"],
                              input=data.getvalue(),stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL,timeout=3,check=False)
        if proc.returncode:
            return "unavailable"
        actual = proc.stdout.decode("utf-8").removesuffix("\n")
        if not actual:
            return "unverified"
        return "match" if unicodedata.normalize("NFC",actual)==unicodedata.normalize("NFC",expected) else "unverified"
    except (OSError,ValueError,subprocess.TimeoutExpired):
        return "unavailable"
