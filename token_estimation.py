"""Deterministic offline token estimates, not any model's exact tokenizer.

The weights are planning assumptions, not a proven upper bound.
They distinguish common text from Unicode byte size without requiring network
requests, downloaded vocabularies, or a particular model-family tokenizer.
Provider usage is a better anchor for an unchanged request prefix. Random data,
unusual scripts and provider-added framing can still exceed this estimate;
callers must retain their context-overflow recovery and output reservation.

Every code point has a fixed, positive weight in twelfth-token units. Rounding
only once makes concatenation monotone and keeps the difference between a
whole-text estimate and the sum of two segment estimates at most one token.
Media and protocol framing are the caller's responsibility, not text here.
"""

ESTIMATOR_NAME = 'unicode_weighted_estimate'


def _token_units(char: str) -> int:
    value = ord(char)
    if char.isspace():
        # Whitespace is compressible but must not disappear from the budget.
        return 3
    if value < 128:
        if 'a' <= char <= 'z' or 'A' <= char <= 'Z':
            # Approximate common English/code without adding a second large
            # safety margin on top of the caller's checkpoint threshold.
            return 4
        if '0' <= char <= '9' or value >= 32 and value != 127:
            return 6                 # Digits and printable punctuation
        return 12                    # Non-whitespace controls
    if (
        0x2E80 <= value <= 0x9FFF       # CJK radicals, kana, ideographs
        or 0xAC00 <= value <= 0xD7AF    # Hangul syllables
        or 0xF900 <= value <= 0xFAFF    # CJK compatibility ideographs
        or 0xFF00 <= value <= 0xFFEF    # Full-width/half-width CJK forms
        or 0x20000 <= value <= 0x323AF  # Supplementary CJK ideographs
    ):
        return 15
    if 0x2600 <= value <= 0x27BF or 0x1F000 <= value <= 0x1FAFF:
        # Count emoji components separately, including flags and skin tones;
        # a displayed grapheme is not necessarily a single model token.
        return 36
    if value > 0xFFFF or 0xD800 <= value <= 0xDFFF:
        # Also handles unpaired surrogates without attempting UTF-8 encoding.
        return 36
    if value <= 0x024F:
        return 12                    # Latin extensions
    return 18                        # Other scripts, marks and format chars


def estimate_text(text: str, model: str = '') -> int:
    """Estimate text tokens in O(len(text)) time and O(1) additional memory.

    ``model`` is accepted for caller compatibility, but does not select a
    tokenizer or alter weights. Model identity must still bind usage anchors
    in the caller. Empty input costs zero; images/base64 image payloads should
    be replaced and counted separately by the caller before invoking this.
    """
    if not isinstance(text, str):
        raise TypeError('text must be a string')
    return (sum(_token_units(char) for char in text) + 11) // 12
