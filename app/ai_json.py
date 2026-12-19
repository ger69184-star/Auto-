"""
v5.7 🧠 Разбор ответов нейросетей — один надёжный набор для всех ИИ программы (vision-проверка, слепая охота,
ИИ-охотник).

Маленькие локальные модели (qwen3-vl:2b, moondream, llava) часто отвечают «почти JSON»: с рассуждениями
<think>…</think>, в ```json-обёртке, с висячими запятыми, True/None в стиле Python, «ёлочками» вместо кавычек,
с пояснением до и после объекта, а числа пишут словами и с валютой («~15 000 ₽», «12k», «высокая»). Раньше
каждый модуль разбирал это по-своему, и жадный поиск «{.*}» склеивал два объекта в один — ответ терялся.
"""
from __future__ import annotations

import json
import re

_THINK_RX = re.compile(r"<think>.*?(?:</think>|$)", re.S | re.I)
_FENCE_RX = re.compile(r"^```(?:json|JSON)?\s*|\s*```$", re.M)


def _loads(text: str):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def loads_loose(text: str) -> dict | None:
    """JSON с типичными огрехами моделей: висячие запятые, True/False/None, «умные» кавычки, комментарии //."""
    if not text:
        return None
    v = _loads(text)
    if isinstance(v, dict):
        return v
    t = re.sub(r"(?m)(^|[\s,{\[])//[^\n\"]*$", r"\1", text)
    t = (t.replace("\u201c", '"').replace("\u201d", '"').replace("\u201e", '"')
         .replace("\u00ab", '"').replace("\u00bb", '"'))
    t = re.sub(r",\s*([}\]])", r"\1", t)
    t = re.sub(r"(?<=[:\[,\s])True(?=[\s,}\]])", "true", t)
    t = re.sub(r"(?<=[:\[,\s])False(?=[\s,}\]])", "false", t)
    t = re.sub(r"(?<=[:\[,\s])None(?=[\s,}\]])", "null", t)
    v = _loads(t)
    if isinstance(v, dict):
        return v
    # одинарные кавычки вместо двойных ({'answer': 'да'}) — только если двойных нет совсем
    if '"' not in t and "'" in t:
        v = _loads(t.replace("'", '"'))
        if isinstance(v, dict):
            return v
    return None


def _balanced_objects(text: str):
    """Все сбалансированные {...} верхнего уровня по порядку (строки в кавычках учитываются)."""
    depth, in_str, esc, start = 0, False, False, -1
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"' and depth > 0:
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0 and start >= 0:
                yield text[start:i + 1]
                start = -1


def extract_json(text: str, want: tuple[str, ...] = ()) -> dict | None:
    """
    Первый разборчивый JSON-объект из ответа модели. `want` — ключи, по которым узнаём «тот самый» объект, если
    модель написала несколько (например, пример из подсказки и свой ответ): берём первый, где есть любой из них.
    """
    if not text or not isinstance(text, str):
        return None
    text = _THINK_RX.sub("", text)
    text = _FENCE_RX.sub("", text.strip()).strip()
    v = loads_loose(text)
    if v is not None:
        return v
    first = None
    for chunk in _balanced_objects(text):
        d = loads_loose(chunk)
        if d is None:
            continue
        if not want or any(k in d for k in want):
            return d
        first = first or d
    if first is not None:
        return first
    # оборванный ответ (кончились токены): «{"answer": "да", "confidence": 80» — пробуем дозакрыть
    start = text.find("{")
    if start >= 0:
        tail = text[start:].rstrip().rstrip(",")
        if tail.count('"') % 2:
            tail += '"'
        opened = tail.count("{") - tail.count("}")
        if 0 < opened <= 3:
            return loads_loose(tail + "}" * opened)
    return None


_CONF_WORDS = (
    (("очень высок", "very high", "certain", "уверен", "точно", "definitely"), 90),
    (("высок", "high", "strong", "сильн"), 80),
    (("средн", "medium", "moderate", "умерен"), 55),
    (("очень низк", "very low", "none", "нет уверенности"), 10),
    (("низк", "low", "слаб", "weak", "сомнит"), 25),
)


def confidence(v, default: int = 0) -> int:
    """Уверенность модели → 0..100: 82, «82%», 0.82, «0,82», «высокая», «medium», «8/10»."""
    if isinstance(v, bool):
        return 80 if v else 20
    if isinstance(v, (int, float)):
        cf = float(v)
    else:
        s = str(v or "").strip().lower()
        if not s:
            return default
        m = re.search(r"(\d+(?:[.,]\d+)?)\s*/\s*(\d+)", s)
        if m and float(m.group(2)) > 0:
            return max(0, min(100, int(round(float(m.group(1).replace(",", ".")) / float(m.group(2)) * 100))))
        m = re.search(r"\d+(?:[.,]\d+)?", s)
        if m:
            cf = float(m.group(0).replace(",", "."))
        else:
            for words, val in _CONF_WORDS:
                if any(w in s for w in words):
                    return val
            return default
    if 0 < cf <= 1 and not (isinstance(v, int) and cf == 1):
        cf *= 100  # доля (0.82), а не проценты
    return max(0, min(100, int(round(cf))))


def to_bool(v):
    """True / False / None (не понятно): true, «да», yes, 1, «есть», «виден» — и наоборот."""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    s = str(v if v is not None else "").strip().lower().rstrip(".!")
    if s in ("true", "yes", "y", "да", "1", "есть", "виден", "видно", "visible"):
        return True
    if s in ("false", "no", "n", "нет", "0", "не виден", "не видно", "none", "null", "отсутствует"):
        return False
    return None


_K_RX = re.compile(r"(\d+(?:[.,]\d+)?)\s*(k|к|тыс|тысяч|т\.?р)", re.I)


def rub(v, hi: int = 50_000_000) -> int:
    """Цена от модели → рубли: 15000, «15 000 ₽», «~15000 руб», «15k», «15 тыс», «12–18 тыс» (середина)."""
    if isinstance(v, bool) or v is None:
        return 0
    if isinstance(v, (int, float)):
        n = float(v)
    else:
        s = str(v).replace("\u00a0", " ").replace("\u202f", " ").strip().lower()
        if not s:
            return 0
        s = re.sub(r"(?<=\d)[ ](?=\d{3}\b)", "", s)  # «15 000» → «15000»
        rng = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:-|–|—|до)\s*(\d+(?:[.,]\d+)?)\s*(k|к|тыс|тысяч)?", s)
        if rng:
            a, b = float(rng.group(1).replace(",", ".")), float(rng.group(2).replace(",", "."))
            mult = 1000 if rng.group(3) else 1
            n = (a + b) / 2 * mult
        else:
            m = _K_RX.search(s)
            if m:
                n = float(m.group(1).replace(",", ".")) * 1000
            else:
                m = re.search(r"\d+(?:[.,]\d+)?", s)
                if not m:
                    return 0
                num = m.group(0)
                # «15.000» / «15,000» — разделитель тысяч, а не дробь
                if re.fullmatch(r"\d{1,3}[.,]\d{3}", num):
                    num = num.replace(".", "").replace(",", "")
                n = float(num.replace(",", "."))
    if n <= 0:
        return 0
    return int(min(hi, round(n)))
