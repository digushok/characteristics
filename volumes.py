"""Объёмы памяти: разбор текста, близость значений, партии и автоматический подбор.

Главное правило: у одного товара категории — своё значение характеристики, повторов нет.
Свежие партии получают точный объём, партии постарше — ближайшее свободное значение:
сначала то же число в другой единице (32 МБ вместо 32 ГБ), потом соседние числа (31 ГБ, 33 ГБ…).
"""
import math
import re
from collections import namedtuple

UNITS = ["КБ", "МБ", "ГБ", "ТБ"]
POW = {"КБ": 1, "МБ": 2, "ГБ": 3, "ТБ": 4}
_FIRST = {"к": "КБ", "k": "КБ", "м": "МБ", "m": "МБ", "г": "ГБ", "g": "ГБ", "т": "ТБ", "t": "ТБ"}

DEFAULT_SETTINGS = {
    "units": ["ГБ", "МБ", "ТБ", "КБ"],     # приоритет единиц для «того же числа в другой единице»
    "units_off": [],                        # единицы, которые не использовать
    "same_number_first": True,              # 32 МБ ближе, чем 30 ГБ
    "max_error": 50,                        # % — насколько соседнее число может отличаться от объёма
    "batch_hours": 48,                      # карточки одной партии созданы в пределах N часов
    "batch_max": 7,                         # объёмов в партии не больше
}

Vol = namedtuple("Vol", "n u")             # число и единица: Vol(32, "ГБ")

_RX = re.compile(
    r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*"
    r"(килобайт\w*|мегабайт\w*|гигабайт\w*|терабайт\w*|[кмгт]байт\w*|[кмгт]б|[kmgt]b(?:yte)?s?)"
    r"(?![a-zа-яё])"
    r"(\s*/\s*[сs]|\s*ps\b|\s*в\s*сек)?",
    re.I,
)


def num_text(n):
    if n == int(n):
        return str(int(n))
    return ("%.3f" % n).rstrip("0").rstrip(".").replace(".", ",")


def key_of(v):
    return f"{num_text(v.n)}|{v.u}"


def text_of(v):
    return f"{num_text(v.n)} {v.u}"


def parse_all(text):
    """Все объёмы в тексте, кроме скоростей (100 МБ/с)."""
    out = []
    for m in _RX.finditer(str(text or "")):
        if m.group(3):
            continue
        n = float(m.group(1).replace(",", "."))
        u = _FIRST.get(m.group(2)[0].lower())
        if u and n > 0:
            out.append(Vol(n, u))
    return out


def parse(text):
    """Первый объём в тексте: «Карта памяти 64 ГБ, 100 МБ/с» → Vol(64, 'ГБ')."""
    a = parse_all(text)
    return a[0] if a else None


def value_key(text):
    """Ключ значения для проверки повторов: «32 Гб» и «32 ГБ» — одно и то же."""
    v = parse(text)
    if v and re.fullmatch(r"\s*[\d.,]+\s*\S+\s*", str(text)):
        return key_of(v)
    t = re.sub(r"\s+", " ", str(text or "")).strip().lower()
    return ("txt:" + t) if t else ""


def size(v):
    return v.n * 1024 ** POW[v.u]


def settings_of(s):
    out = dict(DEFAULT_SETTINGS)
    out.update({k: v for k, v in (s or {}).items() if k in DEFAULT_SETTINGS})
    units = [u for u in out["units"] if u in UNITS]
    out["units"] = units + [u for u in UNITS if u not in units]
    return out


def forms(actual):
    """Равнозначные записи объёма (1 ТБ = 1024 ГБ), только при точном соответствии, без округления.

    2048 ГБ → [2048 ГБ, 2 ТБ]; 2 ТБ → [2 ТБ, 2048 ГБ]; 960 ГБ → [960 ГБ] (0,9375 ТБ — не целое, не пересчитываем).
    Первая запись — исходная (как в названии)."""
    out = [actual]
    if actual.u == "ТБ":
        n = actual.n * 1024
        if abs(n - round(n)) < 1e-9:
            out.append(Vol(float(round(n)), "ГБ"))
    elif actual.u == "ГБ" and actual.n == int(actual.n) and int(actual.n) % 1024 == 0:
        out.append(Vol(actual.n / 1024, "ТБ"))
    return out


def rank(actual, cand, s):
    """Насколько значение cand подходит товару с объёмом actual. Меньше — лучше; None — не подходит.

    Точный объём — любая равнозначная запись (2048 ГБ и 2 ТБ). «То же число в другой единице» — число любой
    из записей: для 2048 ГБ подходят и 2 ГБ, 2 МБ (от 2 ТБ), и 2048 МБ, 2048 ТБ (от 2048 ГБ)."""
    fs = forms(actual)
    own = {f.u for f in fs}                       # единицы самого объёма — не выключаются настройками
    for i, f in enumerate(fs):
        if cand.n == f.n and cand.u == f.u:
            return (0, 0.0, i, 0, cand.n)
    off = cand.u in s["units_off"]
    urank = 0 if cand.u == actual.u else 1 + s["units"].index(cand.u)
    frac = 0 if cand.n == int(cand.n) else 1
    if any(cand.n == f.n for f in fs):            # то же число в другой единице: выключенная единица не берётся
        return None if off else (1 if s["same_number_first"] else 3, 0.0, urank, frac, cand.n)
    if off and cand.u not in own:                 # соседние числа: в единицах самого объёма — всегда можно
        return None
    err = abs(size(cand) - size(actual)) / size(actual)
    if err * 100 > s["max_error"] + 1e-9:
        return None
    return (2, round(err, 6), frac, urank, cand.n)


def generate(actual, s, per_unit=40):
    """Значения для характеристики без справочника (свободный текст)."""
    fs = forms(actual)
    own = {f.u for f in fs}
    out = [Vol(f.n, u) for f in fs for u in UNITS if u in own or u not in s["units_off"]]
    e = s["max_error"] / 100
    for u in UNITS:
        if u not in own and u in s["units_off"]:
            continue
        lo = size(actual) * (1 - e) / 1024 ** POW[u]
        hi = size(actual) * (1 + e) / 1024 ** POW[u]
        a, b = max(1, math.ceil(lo)), math.floor(hi)
        if b < a:
            continue
        center = size(actual) / 1024 ** POW[u]
        ns = sorted(range(a, b + 1) if b - a < 5000 else
                    range(max(a, int(center) - per_unit), min(b, int(center) + per_unit) + 1),
                    key=lambda n: abs(n - center))[:per_unit]
        out += [Vol(float(n), u) for n in ns]
    seen, res = set(), []
    for v in out:
        if key_of(v) not in seen:
            seen.add(key_of(v))
            res.append(v)
    return res


def candidates(actual, options, s, limit=40):
    """Подходящие значения по порядку близости: [(индекс в options, rank)]."""
    res = []
    for i, o in enumerate(options):
        v = o.get("vol")
        if not v:
            continue
        r = rank(actual, v, s)
        if r is not None:
            res.append((i, r))
    res.sort(key=lambda x: x[1])
    return res[:limit]


# ------------------------------------------------------------------ партии
def make_batches(rows, s, overrides=None):
    """Делит товары на партии.

    rows: [{pid, created (секунды), vkey (ключ фактического объёма или None)}].
    Карточки партии созданы в пределах batch_hours, объёмы в партии не повторяются, не больше batch_max.
    overrides: {pid: "a:<pid>" — в ту же партию, что товар pid; "m:<имя>" — своя партия}.
    Возвращает {pid: batch_id} и список партий от свежей к старой.
    """
    overrides = overrides or {}
    window = s["batch_hours"] * 3600
    auto = sorted((r for r in rows if r["pid"] not in overrides), key=lambda r: (r["created"], r["pid"]))
    groups = []                                   # [{start, members, vols}]
    for r in auto:
        g = next((g for g in groups if r["created"] - g["start"] <= window and len(g["members"]) < s["batch_max"]
                  and (r["vkey"] is None or r["vkey"] not in g["vols"])), None)
        if g is None:
            g = {"start": r["created"], "members": [], "vols": set()}
            groups.append(g)
        g["members"].append(r)
        if r["vkey"]:
            g["vols"].add(r["vkey"])
    of = {}
    for g in groups:
        g["id"] = "a:" + str(min(m["pid"] for m in g["members"]))
        for m in g["members"]:
            of[m["pid"]] = g["id"]
    by_id = {g["id"]: g for g in groups}
    by_pid = {r["pid"]: r for r in rows}
    for pid, target in overrides.items():
        r = by_pid.get(pid)
        if not r:
            continue
        gid = None
        if target.startswith("a:"):
            gid = of.get(int(target[2:])) if target[2:].isdigit() else None
        if gid is None:
            gid = target if target.startswith("m:") else "m:" + target
        g = by_id.get(gid)
        if g is None:
            g = by_id[gid] = {"id": gid, "start": r["created"], "members": [], "vols": set()}
            groups.append(g)
        g["members"].append(r)
        of[pid] = gid
    for g in groups:
        g["newest"] = max(m["created"] for m in g["members"])
        g["start"] = min(m["created"] for m in g["members"])
    groups = [g for g in groups if g["members"]]
    groups.sort(key=lambda g: (-g["newest"], g["id"]))
    return of, groups


NO_BATCH = "none"


def stat_batches(rows, keys):
    """Партии по группам SKU «Статистики Ozon». keys: {pid: ключ группы или None — в базе товара нет}.
    Товары без группы — в отдельной «партии» NO_BATCH (в конце списка, их программа не меняет)."""
    by = {}
    for r in rows:
        k = keys.get(r["pid"])
        gid = ("s:" + k) if k else NO_BATCH
        by.setdefault(gid, {"id": gid, "key": k, "members": []})["members"].append(r)
    of = {}
    for g in by.values():
        cr = [m["created"] for m in g["members"]]
        g["newest"], g["start"] = max(cr), min(cr)
        g["vols"] = {m["vkey"] for m in g["members"] if m["vkey"]}
        for m in g["members"]:
            of[m["pid"]] = g["id"]
    groups = sorted(by.values(), key=lambda g: (g["id"] == NO_BATCH, -g["newest"], g["id"]))
    return of, groups


# ------------------------------------------------------------------ подбор
def auto_plan(order, cands, reserved):
    """Раздаёт значения без повторов — «сдвиг по партиям».

    order: pid по важности (свежие партии первыми); cands: {pid: [(индекс варианта, ключ, ступень)]}
    по близости; reserved: занятые ключи (товары, которые не меняем).
    Самая свежая партия получает точный объём, следующая — следующий по точности свободный вариант
    (32 МБ), и так далее: при появлении новой партии все остальные сдвигаются на ступень.
    Возвращает {pid: индекс варианта или None — свободного значения нет}.
    """
    taken = set(reserved)
    plan = {}
    for pid in order:
        pick = next((c for c in cands.get(pid, []) if c[1] not in taken), None)
        if pick:
            taken.add(pick[1])
            plan[pid] = pick[0]
        else:
            plan[pid] = None
    return plan
