_KEYCAP_TEN = "🔟"
_DIGIT_KEYCAPS = {
    "0": "0️⃣",
    "1": "1️⃣",
    "2": "2️⃣",
    "3": "3️⃣",
    "4": "4️⃣",
    "5": "5️⃣",
    "6": "6️⃣",
    "7": "7️⃣",
    "8": "8️⃣",
    "9": "9️⃣",
}


def keycap_number(n: int) -> str:
    if n <= 0:
        return str(n)
    if n == 10:
        return _KEYCAP_TEN
    if 1 <= n <= 9:
        return _DIGIT_KEYCAPS[str(n)]
    return "".join(_DIGIT_KEYCAPS[d] for d in str(n) if d in _DIGIT_KEYCAPS)