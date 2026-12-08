"""Транслитерация ФИО (рус./каз.) для автоматических логинов."""
import re

_MAP = {
    "а": "a", "ә": "a", "б": "b", "в": "v", "г": "g", "ғ": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "i", "к": "k", "қ": "q", "л": "l", "м": "m", "н": "n",
    "ң": "n", "о": "o", "ө": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ұ": "u",
    "ү": "u", "ф": "f", "х": "h", "һ": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "",
    "ы": "y", "і": "i", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def translit(s: str) -> str:
    out = "".join(_MAP.get(ch, ch) for ch in s.lower())
    return re.sub(r"[^a-z0-9]", "", out)


def login_base(full_name: str) -> str:
    """'Алданов Ерболат Сериевич' -> 'aldanov.e'"""
    parts = [p for p in re.split(r"\s+", full_name.strip()) if p]
    if not parts:
        return "user"
    base = translit(parts[0]) or "user"
    if len(parts) > 1 and translit(parts[1]):
        base += "." + translit(parts[1])[0]
    return base[:40]
