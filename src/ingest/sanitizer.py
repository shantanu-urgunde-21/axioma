"""LaTeX and Markdown OCR output sanitizer."""

import re


class LaTeXSanitizer:
    """Strips OCR detector tags and normalizes LaTeX math delimiters."""

    DET_TOKEN_REGEX = re.compile(r"<\|det\|>|<box>.*?</box>", re.IGNORECASE)
    DISPLAY_MATH_REGEX = re.compile(r"\\\[(.*?)\\\]", re.DOTALL)
    INLINE_MATH_REGEX = re.compile(r"\\\((.*?)\\\)")

    @classmethod
    def sanitize(cls, raw_text: str) -> str:
        if not raw_text:
            return ""
        cleaned = cls.DET_TOKEN_REGEX.sub("", raw_text)
        cleaned = cls.DISPLAY_MATH_REGEX.sub(r"\n$$\n\1\n$$\n", cleaned)
        cleaned = cls.INLINE_MATH_REGEX.sub(r"$\1$", cleaned)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
        return cleaned.strip()
