"""Image processing helpers built on Pillow only.

No external AI services: the dHash and the colour histogram are weak
similarity signals used to support (never prove) a textual match.
"""

import io
import logging

from django.core.exceptions import ValidationError
from PIL import Image, ImageOps

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_DIMENSION = 5000  # reject excessively large images

ALLOWED_FORMATS = {"JPEG", "PNG", "GIF", "WEBP", "BMP"}


def validate_uploaded_image(image_file):
    """Validate an uploaded image file and return a processed Pillow image.

    The returned image has EXIF orientation applied, all EXIF/metadata
    stripped and a guaranteed RGB mode.  Raises ValidationError for
    oversized uploads, corrupt data, unsupported formats or extreme
    dimensions.  The file extension is never trusted.
    """
    if image_file is None:
        return None

    image_file.seek(0, io.SEEK_END)
    size = image_file.tell()
    image_file.seek(0)
    if size > MAX_UPLOAD_BYTES:
        raise ValidationError("Image file exceeds the 5 MB upload limit.")

    try:
        image = Image.open(image_file)
        image.load()
    except Exception as exc:  # noqa: BLE001 - Pillow raises many types
        raise ValidationError("Uploaded file is not a valid image.") from exc

    fmt = (image.format or "").upper()
    if fmt not in ALLOWED_FORMATS:
        raise ValidationError(f"Unsupported image format: {fmt or 'unknown'}.")

    if image.width > MAX_DIMENSION or image.height > MAX_DIMENSION:
        raise ValidationError("Image dimensions are too large (max 5000px).")

    # Apply EXIF orientation, then strip all remaining metadata.
    try:
        image = ImageOps.exif_transpose(image)
    except Exception:  # noqa: BLE001 - bad EXIF should not block the upload
        logger.warning("Could not apply EXIF transpose; using raw image.")

    if image.mode != "RGB":
        image = image.convert("RGB")
    image.info = {}  # strip EXIF and other metadata

    return image


def image_to_bytes(image, fmt="JPEG"):
    """Serialize a processed Pillow image to in-memory bytes."""
    buffer = io.BytesIO()
    image.save(buffer, format=fmt, quality=90)
    buffer.seek(0)
    return buffer.getvalue()


def calculate_dhash(image, hash_size=8):
    """Return a 64-bit difference hash as a 16-char hex string."""
    if image is None:
        return ""
    gray = image.convert("L").resize(
        (hash_size + 1, hash_size), Image.Resampling.LANCZOS
    )
    pixels = gray.tobytes()
    bits = 0
    for row in range(hash_size):
        for col in range(hash_size):
            left = pixels[row * (hash_size + 1) + col]
            right = pixels[row * (hash_size + 1) + col + 1]
            bits = (bits << 1) | (1 if left > right else 0)
    return f"{bits:016x}"


def calculate_color_histogram(image, bins=8):
    """Return 24 normalized values (8 bins per RGB channel)."""
    if image is None:
        return []
    rgb = image.convert("RGB")
    width, height = rgb.size
    total = width * height
    if total == 0:
        return [0.0] * (bins * 3)

    counts = rgb.histogram()  # 256 values per channel for RGB mode
    hist = []
    for channel in range(3):
        channel_counts = counts[channel * 256:(channel + 1) * 256]
        for b in range(bins):
            lo, hi = b * 256 // bins, (b + 1) * 256 // bins
            hist.append(sum(channel_counts[lo:hi]) / total)
    return hist


def hamming_distance(hash1, hash2):
    """Number of differing bits between two hex dHash strings."""
    if not hash1 or not hash2:
        return 64
    return bin(int(hash1, 16) ^ int(hash2, 16)).count("1")


def calculate_photo_similarity(report1, report2):
    """Photo similarity between two reports, 0-100, or None.

    Requires BOTH reports to have stored image hashes and histograms.
    dHash contributes 60%, colour histogram 40%.
    """
    if not (report1.image_hash and report1.image_hist
            and report2.image_hash and report2.image_hist):
        return None
    try:
        distance = hamming_distance(report1.image_hash, report2.image_hash)
        dhash_similarity = 1 - distance / 64
        hist_a = report1.image_hist
        hist_b = report2.image_hist
        overlap = sum(min(a, b) for a, b in zip(hist_a, hist_b))
        histogram_similarity = overlap / 3
        score = 0.60 * dhash_similarity + 0.40 * histogram_similarity
        return round(max(0.0, min(1.0, score)) * 100, 2)
    except (ValueError, TypeError) as exc:
        logger.warning("Photo similarity failed for %s/%s: %s",
                       report1.pk, report2.pk, exc)
        return None
