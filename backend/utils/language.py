"""
Language detection for English, Hindi, and Tamil.

Strategy:
1. Deepgram returns a detected_language field — trust this first.
2. Fallback: langdetect on the transcript text.
3. Fallback: patient's remembered preference from Redis.
4. Default: English.

Tamil and Hindi share some Unicode ranges, so we use script heuristics
in addition to langdetect to reduce misclassification.
"""
import unicodedata
from typing import Optional

from backend.utils.logger import get_logger

log = get_logger(__name__)

SUPPORTED = {"en", "hi", "ta"}
_DEVANAGARI_RANGE = range(0x0900, 0x097F + 1)
_TAMIL_RANGE = range(0x0B80, 0x0BFF + 1)


def _script_hint(text: str) -> Optional[str]:
    """Returns language code based on Unicode script presence."""
    devanagari = 0
    tamil = 0
    for ch in text:
        cp = ord(ch)
        if cp in _DEVANAGARI_RANGE:
            devanagari += 1
        elif cp in _TAMIL_RANGE:
            tamil += 1
    total = len(text) or 1
    if tamil / total > 0.05:
        return "ta"
    if devanagari / total > 0.05:
        return "hi"
    return None


def detect_language(
    transcript: str,
    deepgram_detected: Optional[str] = None,
    fallback: str = "en",
) -> str:
    """
    Returns one of: 'en', 'hi', 'ta'.
    """
    # 1. Trust Deepgram's detection if it's a supported language
    if deepgram_detected:
        code = deepgram_detected.split("-")[0].lower()  # "hi-IN" → "hi"
        if code in SUPPORTED:
            return code

    if not transcript or not transcript.strip():
        return fallback

    # 2. Script-based heuristic (most reliable for Indic)
    hint = _script_hint(transcript)
    if hint:
        return hint

    # 3. langdetect
    try:
        from langdetect import detect as ld_detect
        detected = ld_detect(transcript)
        code = detected.split("-")[0].lower()
        if code in SUPPORTED:
            return code
    except Exception as e:
        log.warning("langdetect_failed", error=str(e))

    return fallback


# ─── Prompt language instructions ─────────────────────────────────────────────

LANGUAGE_INSTRUCTIONS = {
    "en": (
        "Respond in English. Be warm, professional, and concise. "
        "Speak clearly as your response will be converted to speech."
    ),
    "hi": (
        "हिंदी में जवाब दें। गर्मजोशी से और स्पष्ट रूप से बोलें। "
        "आपका जवाब बोला जाएगा, इसलिए सरल भाषा का उपयोग करें।"
        " Always use Devanagari script."
    ),
    "ta": (
        "தமிழில் பதில் சொல்லுங்கள். அன்பாகவும் தெளிவாகவும் பேசுங்கள். "
        "உங்கள் பதில் பேசப்படும், எனவே எளிய மொழியை பயன்படுத்துங்கள்."
        " Always use Tamil script."
    ),
}


def get_language_instruction(lang: str) -> str:
    return LANGUAGE_INSTRUCTIONS.get(lang, LANGUAGE_INSTRUCTIONS["en"])
