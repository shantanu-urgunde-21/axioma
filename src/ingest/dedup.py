"""Perceptual difference-hash deduplication for progressive-reveal slide decks."""

from typing import List, Tuple

from PIL import Image


def difference_hash(image: Image.Image, hash_size: int = 8) -> int:
    """Computes a 64-bit difference hash (dHash) over grayscale resized image."""
    gray = image.convert("L").resize(
        (hash_size + 1, hash_size), Image.Resampling.BILINEAR
    )
    pixels = list(gray.tobytes())
    bits = 0
    width = hash_size + 1
    for row in range(hash_size):
        offset = row * width
        for col in range(hash_size):
            bits = (bits << 1) | int(pixels[offset + col] > pixels[offset + col + 1])
    return bits


def hamming_distance(a: int, b: int) -> int:
    """Returns bit Hamming distance between two integer hashes."""
    return (a ^ b).bit_count()


def deduplicate_slide_images(
    images: List[Image.Image], max_hamming: int = 6
) -> Tuple[List[Image.Image], List[int]]:
    """Collapses consecutive near-duplicate slides, keeping the last slide in each run.

    Returns `(kept_images, dropped_1based_page_numbers)`.
    """
    if len(images) <= 1:
        return list(images), []

    hashes = [difference_hash(img) for img in images]
    kept: List[Image.Image] = []
    dropped_pages: List[int] = []

    for idx, (img, h) in enumerate(zip(images, hashes)):
        is_dup_of_next = (
            idx + 1 < len(images) and hamming_distance(h, hashes[idx + 1]) <= max_hamming
        )
        if is_dup_of_next:
            dropped_pages.append(idx + 1)
        else:
            kept.append(img)

    return kept, dropped_pages
