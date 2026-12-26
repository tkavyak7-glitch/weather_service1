"""Language detection, offline keyword normalization, and translation helpers.

Ensures voice and text queries in any language are understood and answered in
the same language — even when external translation endpoints rate-limit (429).
"""

import re

import code_mix

try:
    from deep_translator import GoogleTranslator, MyMemoryTranslator
except ImportError:  # pragma: no cover - optional fallback if package is missing
    GoogleTranslator = None
    MyMemoryTranslator = None

# Supported language code -> (display name, SpeechRecognition/TTS BCP-47 tag)
SUPPORTED_LANGS = {
    "en": ("English", "en-IN"),
    "te": ("తెలుగు", "te-IN"),
    "hi": ("हिन्दी", "hi-IN"),
    "ta": ("தமிழ்", "ta-IN"),
    "kn": ("ಕನ್ನಡ", "kn-IN"),
    "ml": ("മലയാളം", "ml-IN"),
    "bn": ("বাংলা", "bn-IN"),
    "mr": ("मराठी", "mr-IN"),
    "gu": ("ગુજરાતી", "gu-IN"),
    "pa": ("ਪੰਜਾਬੀ", "pa-IN"),
    "ur": ("اردو", "ur-PK"),
    "es": ("Español", "es-ES"),
    "fr": ("Français", "fr-FR"),
    "de": ("Deutsch", "de-DE"),
    "pt": ("Português", "pt-BR"),
    "it": ("Italiano", "it-IT"),
    "ru": ("Русский", "ru-RU"),
    "ar": ("العربية", "ar-SA"),
    "ja": ("日本語", "ja-JP"),
    "ko": ("한국어", "ko-KR"),
    "zh": ("中文", "zh-CN"),
}

# Unicode script detectors (checked before dropdown fallback)
# Note: Devanagari is shared by Hindi and Marathi; Arabic by Arabic and Urdu.
_SCRIPT_CHECKS = (
    ("te", re.compile(r"[\u0C00-\u0C7F]")),  # Telugu
    ("ta", re.compile(r"[\u0B80-\u0BFF]")),  # Tamil
    ("kn", re.compile(r"[\u0C80-\u0CFF]")),  # Kannada
    ("ml", re.compile(r"[\u0D00-\u0D7F]")),  # Malayalam
    ("bn", re.compile(r"[\u0980-\u09FF]")),  # Bengali
    ("gu", re.compile(r"[\u0A80-\u0AFF]")),  # Gujarati
    ("pa", re.compile(r"[\u0A00-\u0A7F]")),  # Gurmukhi (Punjabi)
    ("hi", re.compile(r"[\u0900-\u097F]")),  # Devanagari (Hindi / Marathi)
    ("ar", re.compile(r"[\u0600-\u06FF]")),  # Arabic / Urdu
    ("ru", re.compile(r"[\u0400-\u04FF]")),  # Cyrillic
    ("ko", re.compile(r"[\uAC00-\uD7AF]")),  # Hangul
    ("ja", re.compile(r"[\u3040-\u30FF]")),  # Hiragana / Katakana
    ("zh", re.compile(r"[\u4E00-\u9FFF]")),  # CJK
)

# Common Latin-script weather/greeting words for auto-detection when dropdown is English
_LATIN_HINTS = {
    "es": ("clima", "tiempo", "lluvia", "llover", "lloverá", "mañana", "temperatura", "paraguas", "viento", "humedad"),
    "fr": ("météo", "meteo", "pluie", "pleuvoir", "pleut", "demain", "température", "parapluie", "humidité"),
    "de": ("wetter", "regen", "regnen", "morgen", "temperatur", "regenschirm", "luftfeuchtigkeit"),
    "pt": ("tempo", "chuva", "chover", "amanhã", "temperatura", "guarda-chuva", "umidade"),
    "it": ("meteo", "pioggia", "piovere", "domani", "temperatura", "ombrello", "umidità"),
}

_TRANSLATOR_CODES = {
    "zh": "zh-CN",
}

_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\U00002600-\U000027BF\uFE0F]")

# Offline weather/day/small-talk keyword fallbacks so hi/ta/kn/ml/es/fr/de work
# even if online translation APIs return HTTP 429 or are unreachable.
_OFFLINE_REPLACEMENTS = (
    # Hindi / Marathi (Devanagari)
    ("तिरुपति", " Tirupati "), ("तिरूपती", " Tirupati "), ("चेन्नई", " Chennai "),
    ("हैदराबाद", " Hyderabad "), ("बेंगलुरु", " Bangalore "), ("मुंबई", " Mumbai "),
    ("दिल्ली", " Delhi "), ("कोलकाता", " Kolkata "), ("पुणे", " Pune "), ("पुण्यात", " in Pune "),
    ("कल", " tomorrow "), ("उद्या", " tomorrow "), ("परसों", " day after tomorrow "),
    ("आज", " today "), ("बारिश", " rain "), ("पाऊस", " rain "), ("वर्षा", " rain "),
    ("छाता", " umbrella "), ("तापमान", " temperature "), ("हवा", " wind "),
    ("नमी", " humidity "), ("आर्द्रता", " humidity "), ("मौसम", " weather "),
    ("कपड़े", " wear "), ("पहन", " wear "), ("नमस्ते", " hello "), ("धन्यवाद", " thanks "),
    # Tamil
    ("திருப்பதி", " Tirupati "), ("சென்னை", " Chennai "), ("ஹைதராபாத்", " Hyderabad "),
    ("பெங்களூரு", " Bangalore "), ("மும்பை", " Mumbai "), ("டெல்லி", " Delhi "),
    ("கொல்கத்தா", " Kolkata "), ("நாளை மறுநாள்", " day after tomorrow "),
    ("நாளை", " tomorrow "), ("இன்று", " today "), ("மழை", " rain "),
    ("குடை", " umbrella "), ("வெப்பநிலை", " temperature "), ("காற்று", " wind "),
    ("ஈரப்பதம்", " humidity "), ("வானிலை", " weather "), ("ஆடை", " wear "),
    ("வணக்கம்", " hello "), ("நன்றி", " thanks "),
    # Kannada
    ("ತಿರುಪತಿ", " Tirupati "), ("ಚೆನ್ನೈ", " Chennai "), ("ಹೈದರಾಬಾದ್", " Hyderabad "),
    ("ಬೆಂಗಳೂರು", " Bangalore "), ("ಮುಂಬೈ", " Mumbai "), ("ದೆಹಲಿ", " Delhi "),
    ("ನಾಡಿದ್ದು", " day after tomorrow "), ("ನಾಳೆ", " tomorrow "), ("ಇಂದು", " today "),
    ("ಮಳೆ", " rain "), ("ಛತ್ರಿ", " umbrella "), ("ತಾಪಮಾನ", " temperature "),
    ("ಗಾಳಿ", " wind "), ("ತೇವಾಂಶ", " humidity "), ("ಹವಾಮಾನ", " weather "),
    ("ಬಟ್ಟೆ", " wear "), ("ನಮಸ್ಕಾರ", " hello "), ("ಧನ್ಯವಾದ", " thanks "),
    # Malayalam
    ("തിരുപ്പതി", " Tirupati "), ("ചെന്നൈ", " Chennai "), ("ഹൈദരാബാദ്", " Hyderabad "),
    ("ബെംഗളൂരു", " Bangalore "), ("മുംബൈ", " Mumbai "), ("ഡൽഹി", " Delhi "),
    ("കൊച്ചി", " Kochi "), ("മറ്റന്നാൾ", " day after tomorrow "),
    ("നാളെ", " tomorrow "), ("ഇന്ന്", " today "), ("മഴ", " rain "),
    ("കുട", " umbrella "), ("താപനില", " temperature "), ("കാറ്റ്", " wind "),
    ("ഈർപ്പം", " humidity "), ("കാലാവസ്ഥ", " weather "), ("വസ്ത്രം", " wear "),
    ("നമസ്കാരം", " hello "), ("നന്ദി", " thanks "),
    # Bengali
    ("কলকাতা", " Kolkata "), ("মুম্বাই", " Mumbai "), ("দিল্লি", " Delhi "),
    ("আগামীকাল", " tomorrow "), ("কাল", " tomorrow "), ("আজ", " today "),
    ("বৃষ্টি", " rain "), ("তাপমাত্রা", " temperature "), ("বাতাস", " wind "),
    ("আর্দ্রতা", " humidity "), ("আবহাওয়া", " weather "), ("নমস্কার", " hello "),
    # Spanish / French / German
    ("lloverá", " rain "), ("llover", " rain "), ("lluvia", " rain "),
    ("mañana", " tomorrow "), ("hoy", " today "), ("temperatura", " temperature "),
    ("viento", " wind "), ("humedad", " humidity "), ("clima", " weather "),
    ("tiempo", " weather "), ("paraguas", " umbrella "),
    ("pleut-il", " rain "), ("pleuvoir", " rain "), ("pluie", " rain "),
    ("demain", " tomorrow "), ("aujourd'hui", " today "), ("température", " temperature "),
    ("vent", " wind "), ("humidité", " humidity "), ("météo", " weather "),
    ("meteo", " weather "), ("parapluie", " umbrella "),
    ("regnen", " rain "), ("regen", " rain "), ("morgen", " tomorrow "),
    ("heute", " today "), ("temperatur", " temperature "), ("luftfeuchtigkeit", " humidity "),
    ("wetter", " weather "), ("regenschirm", " umbrella "),
)


def normalize_lang_code(lang):
    """Normalize 'hi-IN' / 'HI' / 'zh-CN' -> base code ('hi', 'zh', etc.) or None."""
    if not lang:
        return None
    cleaned = str(lang).strip().replace("_", "-").lower()
    if not cleaned or cleaned == "auto":
        return None
    return cleaned.split("-", 1)[0][:2]


def speech_lang_tag(lang_code):
    """Return the proper BCP-47 speech tag for a base language code."""
    code = normalize_lang_code(lang_code) or "en"
    if code in SUPPORTED_LANGS:
        return SUPPORTED_LANGS[code][1]
    return f"{code}-{code.upper()}" if len(code) == 2 else "en-IN"


def detect_script_lang(text, requested_lang=None):
    """Detect language from Unicode script, respecting shared scripts (hi/mr, ar/ur)."""
    req = normalize_lang_code(requested_lang)
    for code, pattern in _SCRIPT_CHECKS:
        if pattern.search(text or ""):
            if code == "hi" and req == "mr":
                return "mr"
            if code == "ar" and req == "ur":
                return "ur"
            return code
    return None


def detect_language(text, requested_lang=None):
    """Determine the best reply language code for a user message."""
    script_lang = detect_script_lang(text, requested_lang)
    if script_lang:
        return script_lang

    req = normalize_lang_code(requested_lang)
    if req and req != "en":
        return req

    lowered = (text or "").lower()
    for code, words in _LATIN_HINTS.items():
        if any(re.search(rf"\b{re.escape(w)}\b", lowered) for w in words):
            return code

    cm_lang = code_mix.detect_codemix(text)
    if cm_lang:
        return cm_lang

    return "en"


def _gt_code(lang_code):
    return _TRANSLATOR_CODES.get(lang_code, lang_code)


def _offline_to_english(text):
    """Replace common non-English weather/city/day terms with English keywords."""
    out = text
    lowered = out.lower()
    # Keep original casing for unknown English city words when replacing Latin phrases
    for src, dst in _OFFLINE_REPLACEMENTS:
        if src.isascii():
            out = re.sub(rf"\b{re.escape(src)}\b", dst, out, flags=re.IGNORECASE)
        elif src in out:
            out = out.replace(src, dst)
        elif src in lowered:
            out = re.sub(re.escape(src), dst, out, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", out).strip()


def _mm_tag(lang_code):
    if lang_code == "en":
        return "en-GB"
    return speech_lang_tag(lang_code)


def _translate_online(text, src_code, dst_code):
    """Try GoogleTranslator first, then MyMemoryTranslator as backup."""
    if GoogleTranslator:
        try:
            res = GoogleTranslator(source=_gt_code(src_code), target=_gt_code(dst_code)).translate(text)
            if res and res.strip():
                return res.strip()
        except Exception:
            pass
    if MyMemoryTranslator and src_code != "auto":
        try:
            res = MyMemoryTranslator(source=_mm_tag(src_code), target=_mm_tag(dst_code)).translate(text)
            if res and res.strip():
                return res.strip()
        except Exception:
            pass
    return None


def to_english(text, source_lang=None):
    """Translate a non-English message to English for intent/city/date parsing."""
    if not text:
        return text
    src = normalize_lang_code(source_lang) or "auto"
    if src == "en":
        return text

    online = _translate_online(text, src, "en")
    if online and online.strip().lower() != text.strip().lower():
        return online

    # Reliable offline fallback when Google/MyMemory are rate-limited or offline
    return _offline_to_english(text)


def from_english(text, target_lang):
    """Translate an English reply into the target language, preserving fallback on error."""
    code = normalize_lang_code(target_lang)
    if not text or not code or code == "en":
        return text
    clean = _EMOJI_RE.sub("", text)
    lines = clean.splitlines()
    translated_lines = []
    any_changed = False
    for line in lines:
        stripped = line.strip()
        if not stripped:
            translated_lines.append("")
            continue
        part = _translate_online(stripped, "en", code)
        if part:
            translated_lines.append(part)
            if part.lower() != stripped.lower():
                any_changed = True
        else:
            translated_lines.append(stripped)
    return "\n".join(translated_lines) if any_changed else text
