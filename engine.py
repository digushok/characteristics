"""Работа с Озоном: товары магазина, характеристики, справочники, применение изменений и откат."""
import hashlib
import os
import re
import threading
import time
import traceback
import uuid
from contextlib import contextmanager
from datetime import datetime

import statdb as SD
import storage as ST
import volumes as VO
from ozon_api import OzonClient, OzonError

LANG = "DEFAULT"
UPDATE_CHUNK = 100            # товаров в одном запросе /v1/product/attributes/update
_demo = {}


# ------------------------------------------------------------------ клиент
def make_client(profile):
    pid = profile["id"]
    path = ST.shop_dir(pid, "api.log")

    def log(s):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            if os.path.exists(path) and os.path.getsize(path) > 5_000_000:
                os.replace(path, path + ".old")
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + s + "\n")

    if profile.get("demo"):
        import mock_ozon
        if pid not in _demo:
            _demo[pid] = mock_ozon.MockOzon(ST.shop_dir(pid, "demo_ozon.json"))
        return OzonClient("demo", "demo", log=log, demo=_demo[pid], speed=0.02)
    if not profile.get("client_id") or not profile.get("api_key"):
        raise OzonError("Укажите Client-Id и API-ключ во вкладке «Настройки»")
    return OzonClient(profile["client_id"], profile["api_key"], log=log)


def _items(js):
    """Озон в разных версиях кладёт список то в result, то в result.items, то в items."""
    if isinstance(js, dict):
        r = js.get("result", js)
        if isinstance(r, list):
            return r
        if isinstance(r, dict):
            for k in ("items", "products"):
                if isinstance(r.get(k), list):
                    return r[k]
        for k in ("items", "products"):
            if isinstance(js.get(k), list):
                return js[k]
    return []


def _last_id(js):
    if not isinstance(js, dict):
        return ""
    r = js.get("result")
    return str(js.get("last_id") or (r.get("last_id") if isinstance(r, dict) else "") or "")


def roles(client):
    js = client.post("/v1/roles", {})
    rs = js.get("roles") or (js.get("result") or {}).get("roles") if isinstance(js, dict) else []
    out = []
    for r in rs or []:
        out.append({"name": r.get("name") or "", "methods": r.get("methods") or []})
    return {"roles": out, "expires_at": js.get("expires_at") if isinstance(js, dict) else None}


# ------------------------------------------------------------------ каталог
def _ts(s):
    if not s:
        return 0
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0


def _attrs_map(item):
    out = {}
    for a in item.get("attributes") or []:
        if a.get("complex_id"):
            continue
        out[str(a.get("id") or a.get("attribute_id"))] = [
            {"dictionary_value_id": int(v.get("dictionary_value_id") or 0), "value": str(v.get("value") or "")}
            for v in a.get("values") or []]
    return out


def read_attributes(client, filt=None, progress=None):
    """Все товары с характеристиками: /v4/product/info/attributes, страницами по 1000."""
    out, last = [], ""
    while True:
        body = {"filter": dict(filt or {"visibility": "ALL"}), "limit": 1000, "sort_dir": "ASC"}
        if last:
            body["last_id"] = last
        js = client.post("/v4/product/info/attributes", body)
        items = _items(js)
        for it in items:
            out.append({
                "id": int(it.get("id") or it.get("product_id") or 0),
                "offer_id": str(it.get("offer_id") or ""),
                "sku": str(it.get("sku") or ""),
                "name": str(it.get("name") or ""),
                "dcid": int(it.get("description_category_id") or 0),
                "type_id": int(it.get("type_id") or 0),
                "attrs": _attrs_map(it),
            })
        total = js.get("total") if isinstance(js, dict) else None
        try:
            total = int(total or (js.get("result") or {}).get("total") or 0) if isinstance(js, dict) else 0
        except (TypeError, ValueError, AttributeError):
            total = 0
        tick(progress, f"Характеристики товаров: {len(out)}" + (f" из {total}" if total else ""),
             len(out), total or None)
        new_last = _last_id(js)
        if not items or not new_last or new_last == last or len(items) < 1000:
            break
        last = new_last
    return out


def read_info(client, ids, progress=None):
    """Дата создания и SKU: /v3/product/info/list по 1000 товаров."""
    out = {}
    ids = list(ids)
    for i in range(0, len(ids), 1000):
        js = client.post("/v3/product/info/list", {"product_id": [str(x) for x in ids[i:i + 1000]]})
        for it in _items(js):
            sku = it.get("sku") or next((s.get("sku") for s in it.get("sources") or [] if s.get("sku")), "")
            out[int(it.get("id") or 0)] = {"created_at": it.get("created_at") or "", "sku": str(sku or ""),
                                           "archived": bool(it.get("is_archived") or it.get("is_autoarchived"))}
        tick(progress, f"Даты создания карточек: {min(i + 1000, len(ids))} из {len(ids)}",
             min(i + 1000, len(ids)), len(ids))
    return out


def read_tree(client):
    """Названия категорий и типов: {type_id: {"type": ..., "category": ...}}."""
    js = client.post("/v1/description-category/tree", {"language": LANG})
    out = {}

    def walk(nodes, cat_name, dcid):
        for n in nodes or []:
            if n.get("type_id"):
                out[f"{dcid}:{n['type_id']}"] = {"type": n.get("type_name") or "", "category": cat_name}
            name = n.get("category_name") or cat_name
            walk(n.get("children"), name, n.get("description_category_id") or dcid)

    walk(_items(js), "", 0)
    return out


def load_catalog(pid, progress=None):
    profile = ST.get_profile(pid)
    c = make_client(profile)
    with part(progress, 0.0, 0.6):          # характеристики — самое долгое: страницы по 1000 товаров
        prods = read_attributes(c, progress=progress)
    with part(progress, 0.6, 0.93):
        info = read_info(c, [p["id"] for p in prods], progress=progress)
    for p in prods:
        i = info.get(p["id"]) or {}
        p["created_at"] = i.get("created_at") or ""
        p["sku"] = p["sku"] or i.get("sku") or ""
        p["archived"] = i.get("archived", False)
    names = {}
    try:
        if progress:
            progress("Названия категорий…")
        names = read_tree(c)
    except OzonError as e:
        if progress:
            progress(f"Названия категорий не получены ({e}) — нужна роль ключа «Description Category»")
    cat = {"loaded_at": time.strftime("%Y-%m-%d %H:%M"), "products": prods, "names": names}
    ST.save(pid, "catalog.json", cat)
    return cat


def catalog(pid):
    return ST.load(pid, "catalog.json", {"loaded_at": None, "products": [], "names": {}})


def cat_key(p):
    return f"{p['dcid']}:{p['type_id']}"


def categories(cat):
    cnt = {}
    for p in cat["products"]:
        k = cat_key(p)
        cnt[k] = cnt.get(k, 0) + 1
    out = []
    for k, n in cnt.items():
        nm = (cat.get("names") or {}).get(k) or {}
        title = nm.get("type") or nm.get("category") or f"Категория {k}"
        out.append({"key": k, "title": title, "category": nm.get("category") or "", "count": n})
    out.sort(key=lambda x: (-x["count"], x["title"]))
    return out


# ------------------------------------------------------------------ характеристики и справочник
def _split(key):
    a, b = key.split(":")
    return int(a), int(b)


def attributes(pid, key, refresh=False):
    name = f"attrs_{key.replace(':', '_')}.json"
    cached = ST.load(pid, name)
    if cached and not refresh:
        return cached
    dcid, tid = _split(key)
    js = make_client(ST.get_profile(pid)).post("/v1/description-category/attribute",
                                               {"description_category_id": dcid, "type_id": tid, "language": LANG})
    out = [{"id": int(a.get("id")), "name": a.get("name") or "", "dictionary_id": int(a.get("dictionary_id") or 0),
            "is_collection": bool(a.get("is_collection")), "type": a.get("type") or "",
            "group": a.get("group_name") or "", "required": bool(a.get("is_required"))} for a in _items(js)]
    ST.save(pid, name, out)
    return out


def guess_attribute(attrs):
    for words in (("объем", "памят"), ("объём", "памят"), ("емкост",), ("ёмкост",), ("объем",), ("объём",)):
        for a in attrs:
            n = a["name"].lower()
            if all(w in n for w in words):
                return a["id"]
    return None


def is_text(attr):
    """Текстовая характеристика без справочника и не объём (например, «Название модели»):
    значение выбирают из уже встречающихся в магазине или вписывают своё, повторы — норма."""
    if attr.get("dictionary_id") or str(attr.get("type") or "String") not in ("String", "", "string"):
        return False
    return guess_attribute([attr]) is None


def is_model(attr):
    """«Название модели»: у таких значений показываем общий рейтинг модели."""
    return is_text(attr) and "модел" in str(attr.get("name") or "").lower()


def norm_text(t):
    return re.sub(r"\s+", " ", str(t or "")).strip()


def text_options(pid, key, attr):
    """Варианты текстовой характеристики: все значения в магазине (сначала этой категории) и свои добавленные."""
    profile = ST.get_profile(pid)
    aid = str(attr["id"])
    cnt, cnt_all, first = {}, {}, {}
    for p in catalog(pid)["products"]:
        t = norm_text(_cur_text(p["attrs"].get(aid)))
        k = VO.value_key(t)
        if not k:
            continue
        first.setdefault(k, t)
        cnt_all[k] = cnt_all.get(k, 0) + 1
        if cat_key(p) == key:
            cnt[k] = cnt.get(k, 0) + 1
    own = [norm_text(x) for x in (profile.get("text_values") or {}).get(aid) or []]
    out, seen = [], set()
    for k in sorted(first, key=lambda k: (-cnt.get(k, 0), -cnt_all[k], first[k].lower())):
        out.append({"k": k, "t": first[k], "id": 0, "n": cnt.get(k, 0), "n_all": cnt_all[k], "own": False})
        seen.add(k)
    for t in own:
        k = VO.value_key(t)
        if k and k not in seen:
            seen.add(k)
            out.append({"k": k, "t": t, "id": 0, "n": 0, "n_all": 0, "own": True})
    return out


def _demo_rating(k):
    """Демо-магазин без базы «Статистики»: выдуманный, но постоянный рейтинг модели — чтобы было видно, как выглядит."""
    h = int(hashlib.md5(k.encode("utf-8")).hexdigest()[:6], 16)
    return {"r": round(4.0 + (h % 100) / 100, 2), "n": 3 + h % 240} if h % 7 else {"r": None, "n": 0}


def model_ratings(pid, attr):
    """Рейтинг каждой модели магазина — среднее арифметическое рейтингов всех её SKU (у кого есть отзывы):
    {ключ: {r, n — отзывов всего, k — SKU с отзывами, m — SKU в модели}}, пояснение {state, note}."""
    profile = ST.get_profile(pid)
    aid = str(attr["id"])
    skus = {}                       # модель → все SKU с этой моделью
    for p in catalog(pid)["products"]:
        k = VO.value_key(norm_text(_cur_text(p["attrs"].get(aid))))
        if k and p.get("sku"):
            skus.setdefault(k, []).append(str(p["sku"]))
    if profile.get("demo") and not profile.get("ozon_data_db"):
        return ({k: dict(_demo_rating(k), k=len(v), m=len(v)) for k, v in skus.items()},
                {"state": "demo", "note": "демо: рейтинг выдуманный"})
    return SD.model_ratings(profile, skus)


def dictionary(pid, key, attr, refresh=False):
    """Все значения справочника характеристики: [{id, value}]."""
    name = f"dict_{key.replace(':', '_')}_{attr['id']}.json"
    cached = ST.load(pid, name)
    if cached and not refresh:
        return cached["values"]
    dcid, tid = _split(key)
    c = make_client(ST.get_profile(pid))
    vals, last = [], 0
    while len(vals) < 50000:
        js = c.post("/v1/description-category/attribute/values", {
            "attribute_id": attr["id"], "description_category_id": dcid, "type_id": tid,
            "language": LANG, "last_value_id": last, "limit": 2000})
        page = _items(js)
        vals += [{"id": int(v.get("id")), "value": str(v.get("value") or "")} for v in page]
        if not page or not js.get("has_next"):
            break
        last = vals[-1]["id"]
    ST.save(pid, name, {"loaded_at": time.strftime("%Y-%m-%d %H:%M"), "values": vals})
    return vals


# ------------------------------------------------------------------ экран категории
def _never_set(profile):
    return {str(x).strip() for x in profile.get("never") or [] if str(x).strip()}


def is_never(p, never):
    return str(p["id"]) in never or (p.get("sku") and str(p["sku"]) in never) or (p.get("offer_id") in never)


def _cur_text(vals):
    return ", ".join(v["value"] for v in vals or [] if v.get("value"))


def category_view(pid, key, attr_id, refresh_dict=False):
    profile = ST.get_profile(pid)
    s = profile["settings"]
    cat = catalog(pid)
    prods = [p for p in cat["products"] if cat_key(p) == key]
    attrs = attributes(pid, key)
    attr = next((a for a in attrs if a["id"] == int(attr_id)), None)
    if not attr:
        raise OzonError("Нет такой характеристики в этой категории")
    never = _never_set(profile)
    cset = profile["cats"].get(key) or {}
    overrides = {int(k): v for k, v in (cset.get("overrides") or {}).items()}
    hidden = set(cset.get("hidden") or [])      # скрытые партии: не показываются и не меняются, их значения заняты

    # варианты значений
    options, okeys = [], {}

    def add_opt(text, vid, vol=None):
        k = VO.key_of(vol) if vol else VO.value_key(text)
        if not k or k in okeys:
            return okeys.get(k)
        okeys[k] = len(options)
        options.append({"k": k, "t": text, "id": vid, "vol": vol})
        return okeys[k]

    text = is_text(attr)
    ratings, rinfo = (model_ratings(pid, attr) if is_model(attr) else ({}, None))
    if text:
        for o in text_options(pid, key, attr):
            okeys[o["k"]] = len(options)
            rt = ratings.get(o["k"]) or {}
            options.append(dict(o, vol=None, r=rt.get("r"), rn=rt.get("n", 0), rk=rt.get("k", 0), rm=rt.get("m", 0)))
    elif attr["dictionary_id"]:
        for v in dictionary(pid, key, attr, refresh_dict):
            vol = VO.parse(v["value"]) if not VO.value_key(v["value"]).startswith("txt:") else None
            add_opt(v["value"], v["id"], vol)
    rows, brow = [], []
    aid = str(attr["id"])
    for p in prods:
        actual = VO.parse(p["name"])
        cur = p["attrs"].get(aid) or []
        ct = _cur_text(cur)
        row = {"pid": p["id"], "sku": p.get("sku") or "", "offer_id": p["offer_id"], "name": p["name"],
               "created_at": p.get("created_at") or "", "created": _ts(p.get("created_at")),
               "actual": {"k": VO.key_of(actual), "t": VO.text_of(actual)} if actual else None,
               "cur": {"t": ct, "k": VO.value_key(ct) if len(cur) <= 1 else "txt:" + ct.lower(), "raw": cur},
               "never": bool(is_never(p, never)), "archived": p.get("archived", False)}
        if not attr["dictionary_id"] and actual and not text:
            for v in VO.generate(actual, s):
                add_opt(VO.text_of(v), 0, v)
        rows.append((row, actual))
        brow.append({"pid": p["id"], "created": row["created"], "vkey": row["actual"]["k"] if actual else None})

    # партии: у настоящего магазина — только группы SKU «Статистики Ozon», у демо — по дате создания
    stat = None
    if profile.get("demo") and not profile.get("ozon_data_db"):
        of, groups = VO.make_batches(brow, s, overrides)
    else:
        sg, stat = SD.load(profile)
        names = (sg or {}).get("names", {})
        of, groups = VO.stat_batches(brow, {p["id"]: SD.key_of(sg, p) for p in prods})
        for g in groups:
            g["name"] = names.get(g.get("key"), g.get("key") or "")
    real = [g for g in groups if g["id"] != VO.NO_BATCH]
    batches = []
    for n, g in enumerate(groups):
        vols = sorted({m["vkey"] for m in g["members"] if m["vkey"]},
                      key=lambda k: -VO.size(VO.Vol(float(k.split("|")[0].replace(",", ".")), k.split("|")[1])))
        batches.append({"id": g["id"], "n": len(real) - n if g["id"] != VO.NO_BATCH else 0,
                        "none": g["id"] == VO.NO_BATCH, "name": g.get("name") or "", "date": time.strftime("%d.%m.%Y", time.localtime(g["newest"])) if g["newest"] else "",
                        "from": time.strftime("%d.%m.%Y", time.localtime(g["start"])) if g["start"] else "",
                        "count": len(g["members"]), "manual": g["id"].startswith("m:"), "hidden": g["id"] in hidden,
                        "vols": [k.replace("|", " ") for k in vols]})
    border = {g["id"]: i for i, g in enumerate(groups)}

    out_rows, reserved, order, cands_k = [], set(), [], {}
    for row, actual in rows:
        row["batch"] = of.get(row["pid"])
        row["nobatch"] = row["batch"] == VO.NO_BATCH       # нет в «Статистике Ozon» — не меняем
        row["hidden"] = row["batch"] in hidden             # партия скрыта — не меняем
        if text:
            # текстовая: меняется любой товар, кроме «Не трогать» и скрытых партий; повторы не проверяются
            row["cands"], row["missing"], row["managed"] = [], [], False
            row["edit"] = not row["never"] and not row["hidden"]
            out_rows.append(row)
            continue
        cl = VO.candidates(actual, options, s) if actual and not row["nobatch"] and not row["hidden"] else []
        row["cands"] = [[i, r[0], round(r[1] * 100, 1)] for i, r in cl]
        # та же цифра в другой единице, которой нет среди вариантов, — с причиной (видно в списке «Станет»)
        row["missing"] = []
        if cl:
            have = {options[i]["k"] for i, _ in cl}
            fs = VO.forms(actual)
            seen = set()
            low = min(fs, key=lambda f: f.n)        # 2048 ГБ / 2 ТБ → показываем про «2» (2 ГБ, 2 МБ…)
            for v in (VO.Vol(low.n, u) for u in VO.UNITS):
                k = VO.key_of(v)
                if k in have or k in seen or any(v == f for f in fs):
                    continue
                seen.add(k)
                why = ("единица выключена в «Настройках»" if v.u in s["units_off"] else
                       "нет в справочнике Озона" if VO.key_of(v) not in okeys else "не подходит")
                row["missing"].append({"t": VO.text_of(v), "why": why})
        managed = actual and not row["never"] and cl
        if managed:
            cands_k[row["pid"]] = [(i, options[i]["k"], r[0]) for i, r in cl]
            order.append((border.get(row["batch"], 999), VO.size(actual), row["pid"]))
        elif row["cur"]["k"]:
            reserved.add(row["cur"]["k"])
        row["managed"] = bool(managed)
        row["edit"] = bool(not row["never"] and cl)
        out_rows.append(row)
    order.sort()
    plan = VO.auto_plan([x[2] for x in order], cands_k, reserved)

    # внутри партии: сверху самый большой объём, внизу самый маленький (без объёма — в самом низу)
    out_rows.sort(key=lambda r: (border.get(r["batch"], 999), -VO.size(VO.parse(r["actual"]["t"])) if r["actual"] else 1, r["pid"]))
    return {
        "key": key, "attr": attr, "settings": s, "mode": "text" if text else "vol",
        "options": [{k: o[k] for k in ("k", "t", "id", "n", "n_all", "own", "r", "rn", "rk", "rm") if k in o} for o in options],
        "rating": rinfo,
        "rows": out_rows, "batches": batches, "plan": {str(k): v for k, v in plan.items()},
        "dict_size": len(options) if attr["dictionary_id"] or text else None,
        "loaded_at": cat.get("loaded_at"), "stat": stat,
    }


# ------------------------------------------------------------------ фоновые задачи
JOBS = {}


class Progress:
    """Ход задачи для журнала окна и шкалы: progress("текст") — строка журнала, progress("текст", сделано, всего) —
    ещё и доля шкалы. Части задачи получают свой кусок шкалы через `with progress.part(a, b)` (доли 0…1)."""

    def __init__(self, job):
        self.job, self.ranges = job, [(0.0, 1.0)]

    def __call__(self, msg=None, done=None, total=None):
        if msg:
            self.job["log"].append(time.strftime("%H:%M:%S ") + msg)
            self.job["log"] = self.job["log"][-200:]
        if total:
            a, b = self.ranges[-1]
            f = a + (b - a) * max(0.0, min(1.0, float(done) / float(total)))
            self.job["pct"] = max(self.job.get("pct", 0.0), min(99.5, 100 * f))

    @contextmanager
    def part(self, a, b):
        pa, pb = self.ranges[-1]
        self.ranges.append((pa + (pb - pa) * a, pa + (pb - pa) * b))
        try:
            yield
        finally:
            self(None, 1, 1)            # конец своего куска, а не всей шкалы
            self.ranges.pop()


def tick(progress, msg=None, done=None, total=None):
    """Сообщить ход, если задача умеет шкалу (в тестах progress бывает простой функцией)."""
    if not progress:
        return
    if isinstance(progress, Progress):
        progress(msg, done, total)
    elif msg:
        progress(msg)


@contextmanager
def part(progress, a, b):
    if isinstance(progress, Progress):
        with progress.part(a, b):
            yield
    else:
        yield


def start_job(title, fn):
    jid = uuid.uuid4().hex[:8]
    job = {"id": jid, "title": title, "state": "run", "log": [], "result": None, "error": None, "started": time.time(),
           "pct": 0.0}
    JOBS[jid] = job
    progress = Progress(job)

    def run():
        try:
            job["result"] = fn(progress)
            job["state"], job["pct"] = "done", 100.0
        except OzonError as e:
            job["error"] = str(e)
            job["state"] = "error"
        except Exception as e:
            traceback.print_exc()
            job["error"] = f"Внутренняя ошибка: {e}"
            job["state"] = "error"

    threading.Thread(target=run, daemon=True).start()
    return jid


def busy():
    return any(j["state"] == "run" for j in JOBS.values())


# ------------------------------------------------------------------ применение
def _err_text(errors):
    out = []
    for e in errors or []:
        if isinstance(e, dict):
            if str(e.get("level", "")).lower() in ("warning", "warn", "error_level_warning"):
                continue
            out.append(e.get("message") or e.get("description") or e.get("code") or str(e))
        else:
            out.append(str(e))
    return "; ".join(x for x in out if x)


def _send(client, attr_id, items, progress):
    """items: [{offer_id, values}] → {offer_id: (status, error)}."""
    res = {}
    for i in range(0, len(items), UPDATE_CHUNK):
        part = items[i:i + UPDATE_CHUNK]
        body = {"items": [{"offer_id": it["offer_id"], "attributes": [
            {"id": int(attr_id), "complex_id": 0, "values": it["values"]}]} for it in part]}
        js = client.post("/v1/product/attributes/update", body)
        task = js.get("task_id") or (js.get("result") or {}).get("task_id") if isinstance(js, dict) else None
        # шкала: отправка куска — треть его доли, остальное — по товарам, которые Озон уже обработал
        tick(progress, f"Отправлено {min(i + UPDATE_CHUNK, len(items))} из {len(items)}, задача Озона {task}",
             i + 0.3 * len(part), len(items))
        if not task:
            for it in part:
                res[it["offer_id"]] = ("failed", f"Озон не вернул номер задачи: {js}")
            continue
        t0 = time.time()
        while True:
            js = client.post("/v1/product/import/info", {"task_id": task})
            st = {str(x.get("offer_id")): x for x in _items(js)}
            pending = [o for o in (it["offer_id"] for it in part)
                       if str((st.get(o) or {}).get("status", "pending")).lower() in ("pending", "processing", "in_progress", "")]
            tick(progress, None, i + len(part) - 0.7 * len(pending), len(items))
            if not pending or time.time() - t0 > 180:
                break
            if len(pending) < len(part):
                tick(progress, f"Озон обрабатывает: готово {len(part) - len(pending)} из {len(part)}")
            client.sleep(3 * client.speed)
        for it in part:
            x = st.get(it["offer_id"])
            if not x:
                res[it["offer_id"]] = ("pending", "Озон ещё обрабатывает — нажмите «Сверить с Озоном» позже")
                continue
            s = str(x.get("status") or "").lower()
            err = _err_text(x.get("errors"))
            if s in ("imported", "processed", "success", "skipped"):
                res[it["offer_id"]] = ("ok", err)
            elif s in ("pending", "processing", "in_progress"):
                res[it["offer_id"]] = ("pending", "Озон ещё обрабатывает — нажмите «Сверить с Озоном» позже")
            else:
                res[it["offer_id"]] = ("failed", err or s or "ошибка")
    return res


def _patch_catalog(pid, attr_id, values_by_pid):
    with ST._LOCK:
        cat = catalog(pid)
        for p in cat["products"]:
            if p["id"] in values_by_pid:
                p["attrs"][str(attr_id)] = values_by_pid[p["id"]]
        ST.save(pid, "catalog.json", cat)


OFFER = "offer"                 # «характеристика» журнала для смены артикула
OFFER_ATTR = {"id": OFFER, "name": "Артикул"}
OFFER_MAX = 50                  # длина артикула у Озона
OFFER_CHUNK = 250               # товаров в одном /v1/product/update/offer-id


def check_offers(pid, changes):
    """changes: [{pid, new}] → список ошибок (пусто — можно менять). Артикул не пустой, ≤ 50 знаков,
    без повторов в магазине с учётом остальных изменений."""
    prods = catalog(pid)["products"]
    by = {p["id"]: p for p in prods}
    new = {int(c["pid"]): norm_text(c.get("new")) for c in changes}
    errs, final = [], {}
    for p in prods:
        final.setdefault(new.get(p["id"], p["offer_id"]).lower(), []).append(p)
    for x, t in new.items():
        p = by.get(x)
        if not p:
            errs.append(f"Товар {x} не найден — обновите товары из Озона")
        elif not t:
            errs.append(f"{p['offer_id']}: пустой артикул")
        elif len(t) > OFFER_MAX:
            errs.append(f"{t}: длиннее {OFFER_MAX} знаков")
        elif len(final.get(t.lower(), [])) > 1:
            other = next(q for q in final[t.lower()] if q["id"] != x)
            errs.append(f"{t}: такой артикул будет и у «{other['name'][:60]}»")
    return errs


def _send_offers(client, items, progress):
    """items: [{offer_id (старый), new}] → {старый offer_id: (status, error)}."""
    res = {}
    for i in range(0, len(items), OFFER_CHUNK):
        part = items[i:i + OFFER_CHUNK]
        js = client.post("/v1/product/update/offer-id",
                         {"update_offer_id": [{"offer_id": it["offer_id"], "new_offer_id": it["new"]} for it in part]})
        errs = {}
        for e in (js.get("errors") or (js.get("result") or {}).get("errors") or []) if isinstance(js, dict) else []:
            if isinstance(e, dict):
                errs[str(e.get("offer_id") or "")] = e.get("message") or e.get("code") or "ошибка Озона"
        for it in part:
            res[it["offer_id"]] = ("failed", errs[it["offer_id"]]) if it["offer_id"] in errs else ("ok", "")
        tick(progress, f"Артикулы: отправлено {min(i + OFFER_CHUNK, len(items))} из {len(items)}",
             min(i + OFFER_CHUNK, len(items)), len(items))
    return res


def change_offers(pid, key, changes, progress, kind="apply", rollback_of=None):
    """Смена артикулов: changes [{pid, new}]. Запись журнала — как у характеристик (attr_id = "offer"), откат тот же."""
    profile = ST.get_profile(pid)
    if kind != "rollback":
        errs = check_offers(pid, changes)
        if errs:
            raise OzonError("Артикулы не подходят: " + "; ".join(errs[:5]) + (f" и ещё {len(errs) - 5}" if len(errs) > 5 else ""))
    cat = catalog(pid)
    by = {p["id"]: p for p in cat["products"]}
    never = _never_set(profile)
    entry = {"id": ST.new_entry_id(), "time": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind,
             "rollback_of": rollback_of, "key": key, "category": (cat.get("names") or {}).get(key, {}).get("type") or key,
             "attr_id": OFFER, "attr_name": OFFER_ATTR["name"], "items": [], "demo": bool(profile.get("demo"))}
    send = []
    for ch in changes:
        p = by.get(int(ch["pid"]))
        if not p:
            continue
        new = norm_text(ch["new"])
        it = {"pid": p["id"], "offer_id": p["offer_id"], "sku": p.get("sku") or "", "name": p["name"],
              "old": [{"dictionary_value_id": 0, "value": p["offer_id"]}], "new": [{"dictionary_value_id": 0, "value": new}],
              "status": "wait", "error": ""}
        if is_never(p, never) and kind != "rollback":
            it.update(status="skipped", error="товар в списке «Не трогать»")
        elif new == p["offer_id"]:
            it.update(status="skipped", error="артикул уже такой")
        else:
            send.append(it)
        entry["items"].append(it)
    ST.save_entry(pid, entry)
    if not send:
        raise OzonError("Нечего менять")
    progress(f"Меняю артикул у {len(send)} товаров…")
    try:
        res = _send_offers(make_client(profile), [{"offer_id": it["offer_id"], "new": it["new"][0]["value"]} for it in send],
                           progress)
    except OzonError as e:
        for it in send:
            it.update(status="failed", error=str(e))
        ST.save_entry(pid, entry)
        raise
    done = {}
    for it in send:
        st, err = res.get(it["offer_id"], ("failed", "нет в ответе Озона"))
        it.update(status=st, error=err)
        if st == "ok":
            done[it["pid"]] = it["new"][0]["value"]
    _patch_offers(pid, done)
    ST.save_entry(pid, entry)
    ok = sum(1 for it in send if it["status"] == "ok")
    progress(f"Готово: артикул изменён у {ok} из {len(send)}")
    return {"entry": entry["id"], "ok": ok, "total": len(send)}


def _patch_offers(pid, offer_by_pid):
    with ST._LOCK:
        cat = catalog(pid)
        for p in cat["products"]:
            if p["id"] in offer_by_pid:
                p["offer_id"] = offer_by_pid[p["id"]]
        ST.save(pid, "catalog.json", cat)


def apply_changes(pid, key, attr, changes, progress, kind="apply", rollback_of=None):
    """changes: [{pid, values: [{dictionary_value_id, value}]}]. Пишет запись журнала."""
    if attr["id"] == OFFER:
        return change_offers(pid, key, [{"pid": c["pid"], "new": _cur_text(c["values"])} for c in changes], progress,
                             kind, rollback_of)
    profile = ST.get_profile(pid)
    cat = catalog(pid)
    by = {p["id"]: p for p in cat["products"]}
    never = _never_set(profile)
    entry = {"id": ST.new_entry_id(), "time": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind,
             "rollback_of": rollback_of, "key": key, "category": (cat.get("names") or {}).get(key, {}).get("type") or key,
             "attr_id": attr["id"], "attr_name": attr["name"], "items": [], "demo": bool(profile.get("demo"))}
    send = []
    for ch in changes:
        p = by.get(int(ch["pid"]))
        if not p:
            continue
        old = p["attrs"].get(str(attr["id"])) or []
        it = {"pid": p["id"], "offer_id": p["offer_id"], "sku": p.get("sku") or "", "name": p["name"],
              "old": old, "new": ch["values"], "status": "wait", "error": ""}
        if is_never(p, never) and kind != "rollback":
            it.update(status="skipped", error="товар в списке «Не трогать»")
        elif not ch["values"]:
            it.update(status="skipped", error="пустое значение Озон не примет — пропущено")
        else:
            send.append(it)
        entry["items"].append(it)
    ST.save_entry(pid, entry)
    if not send:
        raise OzonError("Нечего менять")
    progress(f"Меняю «{attr['name']}» у {len(send)} товаров…")
    try:
        res = _send(make_client(profile), attr["id"], [{"offer_id": it["offer_id"], "values": it["new"]} for it in send], progress)
    except OzonError as e:
        for it in send:
            it.update(status="failed", error=str(e))
        ST.save_entry(pid, entry)
        raise
    done = {}
    for it in send:
        st, err = res.get(it["offer_id"], ("failed", "нет в ответе Озона"))
        it.update(status=st, error=err)
        if st == "ok":
            done[it["pid"]] = it["new"]
    _patch_catalog(pid, attr["id"], done)
    ST.save_entry(pid, entry)
    ok = sum(1 for it in send if it["status"] == "ok")
    progress(f"Готово: изменено {ok} из {len(send)}")
    return {"entry": entry["id"], "ok": ok, "total": len(send)}


def rollback(pid, eid, progress):
    e = ST.load_entry(pid, eid)
    if not e:
        raise OzonError("Нет такой записи журнала")
    changes = [{"pid": it["pid"], "values": it["old"]} for it in e["items"] if it["status"] in ("ok", "pending")]
    attr = {"id": e["attr_id"], "name": e["attr_name"]}
    r = apply_changes(pid, e["key"], attr, changes, progress, kind="rollback", rollback_of=eid)
    e["rolled_back"] = r["entry"]
    ST.save_entry(pid, e)
    return r


def verify(pid, eid, progress):
    """Сверить запись журнала с Озоном: прочитать текущие значения товаров."""
    e = ST.load_entry(pid, eid)
    if not e:
        raise OzonError("Нет такой записи журнала")
    c = make_client(ST.get_profile(pid))
    ids = [it["pid"] for it in e["items"]]
    now = {}
    offer = e["attr_id"] == OFFER
    for i in range(0, len(ids), 1000):
        tick(progress, f"Читаю товары из Озона: {i} из {len(ids)}", i, len(ids))
        for p in read_attributes(c, {"product_id": [str(x) for x in ids[i:i + 1000]], "visibility": "ALL"}):
            now[p["id"]] = ([{"dictionary_value_id": 0, "value": p["offer_id"]}] if offer
                            else p["attrs"].get(str(e["attr_id"])) or [])
    same = 0
    for it in e["items"]:
        if it["pid"] not in now or it["status"] == "skipped":
            continue
        cur = _cur_text(now[it["pid"]])
        it["now"] = cur
        if VO.value_key(cur) == VO.value_key(_cur_text(it["new"])):
            same += 1
            if it["status"] in ("pending", "failed"):
                it.update(status="ok", error="")
        elif it["status"] == "ok":
            it["error"] = f"сейчас в Озоне: {cur or 'пусто'}"
    e["verified"] = time.strftime("%Y-%m-%d %H:%M:%S")
    ST.save_entry(pid, e)
    if offer:
        _patch_offers(pid, {k: _cur_text(v) for k, v in now.items()})
    else:
        _patch_catalog(pid, e["attr_id"], now)
    progress(f"Совпадает с Озоном: {same} из {len(e['items'])}")
    return {"same": same, "total": len(e["items"])}
