"""«+ Новая партия» (1.13.0): копии карточек самой свежей партии категории — новые артикулы, свободные объёмы,
одна новая «Название модели» на всю партию. Партия сразу получает группу в «Статистике Ozon».

Как считается черновик (всё можно поправить в окне перед созданием):
  • каждая карточка самой свежей партии → копия: то же название (там настоящий объём), фото, описание, размеры,
    вес, НДС, цены и все характеристики;
  • артикул: артикул прошлой партии + «0» (с 1.14.0; занят — ещё «0»), без повторов в магазине;
  • «Объем памяти» — первое свободное значение по точности (точный, та же цифра в другой единице, соседние
    числа): не занято ни одним товаром категории и другими копиями;
  • «Название модели» — у последней партии номер + 1 («EVO 7сд» → «EVO 8сд»), такой модели в магазине ещё нет;
  • группа «Статистики» — имя группы последней партии с номером + 1, иначе новая модель.
Штрихкоды не копируются (иначе Озон склеит копию с прошлой партией) — Озон сразу создаёт свои (с 1.14.0 всегда).

Связь со «Статистикой Ozon»: она только читает файл stat_groups.json в папке данных этой программы
(артикул и ID товара → группа) и, когда соберёт новые карточки, кладёт их в эту группу как ручную. Пока она их
не собрала, эта программа сама показывает их отдельной партией с этим именем (pending_keys).
"""
import json
import os
import re
import time
from collections import Counter

import engine as E
import statdb as SD
import storage as ST
import volumes as VO
from ozon_api import OzonError

# карточки уходят по одной и с паузой (1.16.2, просьба пользователя): так Озон создаёт их строго по возрастанию объёма
IMPORT_CHUNK = 1              # карточек в одном /v3/product/import
IMPORT_PAUSE = 15             # секунд между запросами на создание (после того, как прошлая карточка создана)
BARCODE_CHUNK = 100           # товаров в одном /v1/barcode/generate
PENDING_DAYS = 60             # сколько дней «Статистика» ищет новые карточки по файлу
GROUPS_FILE = "stat_groups.json"
CREATE = "create"             # «характеристика» журнала для создания карточек
CREATE_ATTR = {"id": CREATE, "name": "Новые карточки"}

# поля карточки /v4/product/info/attributes, которые копируются как есть
COPY_FIELDS = ("name", "description_category_id", "type_id", "height", "depth", "width", "dimension_unit",
               "weight", "weight_unit", "primary_image", "color_image")
_NUM = re.compile(r"\d+")
_DATE = re.compile(r"\d{1,2}\.\d{1,2}\.\d{2,4}|\d{4}-\d{2}-\d{2}")


# ------------------------------------------------------------------ номера: «7сд» → «8сд»
def first_number(text):
    m = _NUM.search(str(text or ""))
    return int(m.group()) if m else None


def _replace_num(text, m, new):
    s = str(new).zfill(len(m.group())) if m.group().startswith("0") else str(new)
    return text[:m.start()] + s + text[m.end():]


def bump(text, hint=None, step=1):
    """Число hint в тексте → hint + step (первое такое вхождение); hint нет или не найден — None."""
    text = str(text or "")
    if hint is None:
        return None
    for m in _NUM.finditer(text):
        if int(m.group()) == hint:
            return _replace_num(text, m, hint + step)
    return None


def common_number(texts, skip=()):
    """Число, которое есть во всех текстах (номер партии в артикулах), кроме объёмов; несколько — первое по
    первому тексту. Нет — None."""
    texts = [str(t or "") for t in texts if t]
    if not texts:
        return None
    sets = [{int(m.group()) for m in _NUM.finditer(t)} for t in texts]
    common = set.intersection(*sets) - set(skip)
    if not common:
        return None
    for m in _NUM.finditer(texts[0]):
        if int(m.group()) in common:
            return int(m.group())
    return None


def _free(make, taken, limit=50):
    """make(шаг) → текст; первый, которого нет в taken (без учёта регистра)."""
    for step in range(1, limit):
        t = make(step)
        if t and t.strip().lower() not in taken:
            return t.strip()
    return None


def next_text(text, hint, taken, tail=" "):
    """Следующий свободный вариант текста: номер hint + 1 (+ 2…), без номера — «текст 2», «текст 3»."""
    text = str(text or "").strip()
    if hint is not None and bump(text, hint) is not None:
        t = _free(lambda k: bump(text, hint, k), taken)
        if t:
            return t
    m = re.search(r"^(.*?)(\s*-?)(\d+)$", text)
    if m and hint is None:                 # «… 3» → «… 4»
        n = int(m.group(3))
        t = _free(lambda k: m.group(1) + m.group(2) + str(n + k), taken)
        if t:
            return t
    return _free(lambda k: f"{text}{tail}{k + 1}", taken)


# ------------------------------------------------------------------ черновик
def _batch_number(batch, models, offers, vols):
    """Номер партии: из имени группы «Статистики», иначе из модели, иначе общий номер артикулов (не объём)."""
    for t in [batch.get("name")] + list(models):
        if _DATE.search(str(t or "")):           # автогруппа «Карта памяти 03.12.2026» — там дата, а не номер
            continue
        n = first_number(t)
        if n is not None:
            return n
    return common_number(offers, skip=vols)


def draft(pid, key, vol_id=None, model_id=None):
    """Черновик новой партии по самой свежей партии категории:
    {source: {...}, items: [{src_pid, name, offer_id (старый), new_offer, vol: {i, t, id} или None, price, old_price}],
     model, group, vol_attr, model_attr, vol_options, model_options, notes}."""
    attrs = E.attributes(pid, key)
    vol_id = vol_id or E.guess_attribute(attrs)
    model_id = model_id or next((a["id"] for a in attrs if E.is_model(a)), None)
    if not vol_id:
        raise OzonError("В этой категории нет характеристики объёма — новую партию сделать не из чего")
    vv = E.category_view(pid, key, vol_id)
    if vv["mode"] != "vol":
        raise OzonError("Характеристика объёма в этой категории не найдена")
    batch = next((b for b in vv["batches"] if not b["none"]), None)
    if not batch:
        raise OzonError("В категории нет ни одной партии — не с чего копировать")
    rows = [r for r in vv["rows"] if r["batch"] == batch["id"] and not r["archived"]]
    if not rows:
        raise OzonError("В самой свежей партии нет карточек (все в архиве)")
    by = {p["id"]: p for p in E.catalog(pid)["products"]}
    mv = E.category_view(pid, key, model_id) if model_id else None
    if mv and mv["mode"] != "text":
        mv = None
    models = [r["cur"]["t"] for r in (mv["rows"] if mv else []) if r["batch"] == batch["id"] and r["cur"]["t"]]
    old_model = Counter(models).most_common(1)[0][0] if models else ""
    offers = [r["offer_id"] for r in rows]
    vols = {int(VO.parse(r["name"]).n) for r in rows if VO.parse(r["name"])}
    num = _batch_number(batch, [old_model] if old_model else [], offers, vols)

    taken_offers = {str(p["offer_id"]).strip().lower() for p in by.values()}
    base_used = {r["cur"]["k"] for r in vv["rows"] if r["cur"]["k"]}
    items, used_vals = [], set(base_used)
    notes = []
    # свободные объёмы раздаются от меньшего к большему; в окне — сверху самый большой, как в таблице товаров
    for r in sorted(rows, key=lambda r: VO.size(VO.parse(r["actual"]["t"])) if r["actual"] else 0):
        # артикул по умолчанию (1.14.0, просьба пользователя): артикул прошлой партии + «0» (занят — ещё «0»)
        new_offer = _free(lambda k, o=r["offer_id"].strip(): o + "0" * k, taken_offers)
        taken_offers.add(new_offer.lower())
        vol = None
        for i, rk, err in r["cands"]:
            o = vv["options"][i]
            if o["k"] not in used_vals:
                vol = {"i": i, "t": o["t"], "id": o.get("id") or 0, "k": o["k"], "err": err}
                used_vals.add(o["k"])
                break
        free0 = [vv["options"][i] for i, rk, err in r["cands"] if vv["options"][i]["k"] not in base_used][:20]
        p = by.get(r["pid"]) or {}
        pr = p.get("prices") or {}
        items.append({"src_pid": r["pid"], "src_sku": r["sku"], "name": r["name"], "offer_id": r["offer_id"],
                      "new_offer": new_offer, "actual": (r["actual"] or {}).get("t"), "vol": vol,
                      "vol_cur": r["cur"]["t"], "price": pr.get("price") or "", "old_price": pr.get("old_price") or "",
                      "min_price": pr.get("min_price") or "",
                      "cands": [{"t": o["t"], "id": o.get("id") or 0, "k": o["k"]} for o in free0]})
        if not vol:
            notes.append(f"{r['offer_id']}: нет свободного объёма рядом с {(r['actual'] or {}).get('t') or '—'}")
    items.sort(key=lambda x: -VO.size(VO.parse(x["actual"])) if x["actual"] else 1)
    taken_models = {o["k"] for o in (mv["options"] if mv else [])}
    new_model = next_text(old_model, num, {k[4:] if k.startswith("txt:") else k for k in taken_models}) if old_model else ""
    group_taken = {str(b.get("name") or "").strip().lower() for b in vv["batches"]}
    group = (next_text(batch["name"], num, group_taken) if batch.get("name") and num is not None
             and not _DATE.search(batch["name"])
             and bump(batch["name"], num) is not None else "") or new_model or batch.get("name") or ""
    return {
        "key": key, "source": {"id": batch["id"], "n": batch["n"], "name": batch.get("name") or "", "count": len(rows),
                               "date": batch.get("date") or ""},
        "items": items, "model": new_model, "old_model": old_model, "group": group,
        "vol_attr": {"id": vv["attr"]["id"], "name": vv["attr"]["name"], "dict": bool(vv["attr"].get("dictionary_id"))},
        "model_attr": {"id": mv["attr"]["id"], "name": mv["attr"]["name"]} if mv else None,
        "vol_options": [{"k": o["k"], "t": o["t"], "id": o.get("id") or 0} for o in vv["options"]],
        "used": sorted(k for k in (r["cur"]["k"] for r in vv["rows"]) if k),
        "taken_offers": sorted(taken_offers - {i["new_offer"].lower() for i in items}),
        "notes": notes, "stat": vv.get("stat"), "demo": bool(ST.get_profile(pid).get("demo")),
    }


# ------------------------------------------------------------------ проверка
def check(pid, key, items, model):
    """Ошибки черновика (пусто — можно создавать). items: [{src_pid, new_offer, vol_t, vol_id, price, old_price}]."""
    errs = []
    prods = E.catalog(pid)["products"]
    by = {p["id"]: p for p in prods}
    offers = {str(p["offer_id"]).strip().lower() for p in prods}
    vv_used = {}
    for p in prods:
        if E.cat_key(p) != key:
            continue
        for aid, vals in p["attrs"].items():
            if aid.lstrip("-").isdigit() and int(aid) > 0:
                vv_used.setdefault(aid, set()).add(VO.value_key(E._cur_text(vals)))
    seen_o, seen_v = Counter(), Counter()
    for it in items:
        seen_o[it["new_offer"].strip().lower()] += 1
        if it.get("vol_t"):
            seen_v[VO.value_key(it["vol_t"])] += 1
    if not items:
        errs.append("Нет ни одной карточки")
    for it in items:
        o = it["new_offer"].strip()
        src = by.get(int(it["src_pid"]))
        if not src:
            errs.append(f"Карточка {it['src_pid']} не найдена — обновите товары из Озона")
            continue
        if not o:
            errs.append(f"{src['offer_id']}: пустой артикул")
        elif len(o) > E.OFFER_MAX:
            errs.append(f"{o}: длиннее {E.OFFER_MAX} знаков")
        elif o.lower() in offers:
            errs.append(f"{o}: такой артикул уже есть в магазине")
        elif seen_o[o.lower()] > 1:
            errs.append(f"{o}: повторяется в новой партии")
        if not it.get("vol_t"):
            errs.append(f"{o or src['offer_id']}: не выбран объём")
        else:
            k = VO.value_key(it["vol_t"])
            if seen_v[k] > 1:
                errs.append(f"{o}: объём {it['vol_t']} повторяется в новой партии")
            elif k in vv_used.get(str(it.get("vol_attr")), set()):
                errs.append(f"{o}: объём {it['vol_t']} уже занят в категории")
        for f in ("price", "old_price"):
            v = str(it.get(f) or "").replace(",", ".").replace(" ", "")
            if f == "price" or v:
                try:
                    if float(v) <= 0:
                        raise ValueError
                except ValueError:
                    errs.append(f"{o}: {'цена' if f == 'price' else 'зачёркнутая цена'} — не число больше нуля")
        try:
            p, op = float(str(it.get("price") or 0).replace(",", ".")), float(str(it.get("old_price") or 0).replace(",", "."))
            if op and p >= op:
                errs.append(f"{o}: цена должна быть ниже зачёркнутой")
        except ValueError:
            pass
    if not str(model or "").strip() and any(it.get("model_attr") for it in items):
        errs.append("Не задано «Название модели»")
    return errs


# ------------------------------------------------------------------ создание
def _num(v):
    s = str(v if v is not None else "").replace(",", ".").replace(" ", "").strip()
    try:
        f = float(s)
    except ValueError:
        return s
    return str(int(f)) if f == int(f) else str(f)


def build_item(raw, info, it, vol_attr, model_attr, model):
    """Карточка для /v3/product/import: копия raw (/v4/product/info/attributes) с новым артикулом, объёмом и моделью.
    Штрихкод не копируется. Сложные характеристики (видео) не копируются."""
    out = {k: raw[k] for k in COPY_FIELDS if raw.get(k) not in (None, "")}
    out["offer_id"] = it["new_offer"].strip()
    out["images"] = [x for x in raw.get("images") or [] if isinstance(x, str)] or \
        [x.get("file_name") for x in raw.get("images") or [] if isinstance(x, dict) and x.get("file_name")]
    if raw.get("images360"):
        out["images360"] = [x for x in raw["images360"] if isinstance(x, str)]
    if raw.get("pdf_list"):
        out["pdf_list"] = raw["pdf_list"]
    attrs = []
    for a in raw.get("attributes") or []:
        aid = int(a.get("id") or a.get("attribute_id") or 0)
        if a.get("complex_id") or aid in (int(vol_attr), int(model_attr or 0)):
            continue
        vals = [{"dictionary_value_id": int(v.get("dictionary_value_id") or 0), "value": str(v.get("value") or "")}
                for v in a.get("values") or []]
        attrs.append({"complex_id": 0, "id": aid, "values": vals})
    attrs.append({"complex_id": 0, "id": int(vol_attr),
                  "values": [{"dictionary_value_id": int(it.get("vol_id") or 0), "value": it["vol_t"]}]})
    if model_attr and str(model or "").strip():
        attrs.append({"complex_id": 0, "id": int(model_attr), "values": [{"dictionary_value_id": 0, "value": model.strip()}]})
    out["attributes"] = attrs
    out["price"] = _num(it.get("price"))
    if str(it.get("old_price") or "").strip():
        out["old_price"] = _num(it["old_price"])
    if str(it.get("min_price") or "").strip() and _num(it["min_price"]) not in ("0", ""):
        out["min_price"] = _num(it["min_price"])
    out["vat"] = str((info or {}).get("vat") or "0")
    out["currency_code"] = (info or {}).get("currency_code") or "RUB"
    return out


def _import(client, items, progress):
    """items: карточки /v3/product/import → {offer_id: (status, error, product_id)}."""
    res = {}
    for i in range(0, len(items), IMPORT_CHUNK):
        part = items[i:i + IMPORT_CHUNK]
        if i:
            E.tick(progress, f"Пауза {IMPORT_PAUSE} с перед следующей карточкой…", i, len(items))
            client.sleep(IMPORT_PAUSE * client.speed)
        js = client.post("/v3/product/import", {"items": part})
        r = js.get("result") if isinstance(js, dict) else None
        task = (r or {}).get("task_id") if isinstance(r, dict) else None
        task = task or (js.get("task_id") if isinstance(js, dict) else None)
        E.tick(progress, f"Отправлено {min(i + IMPORT_CHUNK, len(items))} из {len(items)}, задача Озона {task}",
               i + 0.3 * len(part), len(items))
        if not task:
            for it in part:
                res[it["offer_id"]] = ("failed", f"Озон не вернул номер задачи: {js}", 0)
            continue
        t0, st = time.time(), {}
        while True:
            js = client.post("/v1/product/import/info", {"task_id": task})
            st = {str(x.get("offer_id")): x for x in E._items(js)}
            pending = [it["offer_id"] for it in part
                       if str((st.get(it["offer_id"]) or {}).get("status", "pending")).lower()
                       in ("pending", "processing", "in_progress", "")]
            E.tick(progress, None, i + len(part) - 0.7 * len(pending), len(items))
            if not pending or time.time() - t0 > 300:
                break
            client.sleep(3 * client.speed)
        for it in part:
            x = st.get(it["offer_id"]) or {}
            s = str(x.get("status") or "").lower()
            pid = int(x.get("product_id") or 0)
            err = E._err_text(x.get("errors"))
            if s in ("imported", "processed", "success", "skipped") or (pid and s not in ("failed", "error")):
                res[it["offer_id"]] = ("ok", err, pid)
            elif not x or s in ("pending", "processing", "in_progress", ""):
                res[it["offer_id"]] = ("pending", "Озон ещё обрабатывает — нажмите «Сверить с Озоном» позже", pid)
            else:
                res[it["offer_id"]] = ("failed", err or s or "ошибка", pid)
    return res


def _groups_path():
    return os.path.join(ST.DATA, GROUPS_FILE)


def load_groups():
    try:
        with open(_groups_path(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) and isinstance(d.get("items"), list) else {"items": []}
    except (OSError, ValueError):
        return {"items": []}


def remember_group(profile, items, group):
    """Записать «артикул / ID товара → группа» для «Статистики Ozon» (она только читает этот файл)."""
    shop = profile.get("ozon_data_shop") or ""
    if not shop and not (profile.get("demo") and not profile.get("ozon_data_db")):
        try:
            shop, _ = SD.pick_shop(SD.db_path(profile), profile)
        except SD.StatError:
            shop = ""
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - PENDING_DAYS * 86400))
    with ST._LOCK:
        d = load_groups()
        keep = [x for x in d["items"] if str(x.get("at") or "") >= cutoff]
        for it in items:
            keep.append({"profile": profile["id"], "shop": shop, "client_id": str(profile.get("client_id") or ""),
                         "offer_id": it["offer_id"], "product_id": int(it.get("pid") or 0), "group": group, "at": now})
        d = {"note": "Новые партии из «Характеристик Ozon»: «Статистика Ozon» кладёт эти карточки в группу group "
                     "(как ручную), когда их соберёт. Файл только читается ею.", "items": keep}
        ST._write(_groups_path(), d)
    return shop


def pending_keys(profile):
    """{product_id: группа} карточек, созданных «+ Новая партия», — пока «Статистика» их не собрала."""
    out = {}
    for x in load_groups()["items"]:
        if x.get("profile") == profile["id"] and x.get("product_id"):
            out[int(x["product_id"])] = x.get("group") or ""
    return out


def _vol_size(t):
    v = VO.parse(t or "")
    return VO.size(v) if v else float("inf")


def create(pid, key, items, model, group, barcodes, progress):
    """Создать карточки новой партии. items: [{src_pid, new_offer, vol_t, vol_id, price, old_price, min_price}]."""
    profile = ST.get_profile(pid)
    attrs = E.attributes(pid, key)
    vol_attr = E.guess_attribute(attrs)
    model_attr = next((a["id"] for a in attrs if E.is_model(a)), None)
    for it in items:
        it["vol_attr"], it["model_attr"] = vol_attr, model_attr
    act = {int(p["id"]): VO.text_of(VO.parse(p["name"])) if VO.parse(p["name"]) else ""
           for p in E.catalog(pid)["products"]}
    vol = {it["new_offer"].strip(): it["vol_t"] for it in items}
    # карточки создаются от меньшего объёма к большему (1.16.0, просьба пользователя): 32 ГБ, 64 ГБ … 1 ТБ
    items = sorted(items, key=lambda it: _vol_size(act.get(int(it["src_pid"])) or it.get("vol_t")))
    errs = check(pid, key, items, model)
    if errs:
        raise OzonError("Черновик не подходит: " + "; ".join(errs[:5]) + (f" и ещё {len(errs) - 5}" if len(errs) > 5 else ""))
    group = str(group or "").strip() or str(model or "").strip()
    if not group:
        raise OzonError("Укажите имя группы для «Статистики Ozon»")
    c = E.make_client(profile)
    cat = E.catalog(pid)
    src_ids = sorted({int(it["src_pid"]) for it in items})
    with E.part(progress, 0.0, 0.15):
        progress(f"Читаю {len(src_ids)} карточек-образцов из Озона…")
        raw, last = {}, ""
        for i in range(0, len(src_ids), 1000):
            body = {"filter": {"product_id": [str(x) for x in src_ids[i:i + 1000]], "visibility": "ALL"}, "limit": 1000}
            for x in E._items(c.post("/v4/product/info/attributes", body)):
                raw[int(x.get("id") or x.get("product_id") or 0)] = x
        info = {}
        js = c.post("/v3/product/info/list", {"product_id": [str(x) for x in src_ids]})
        for x in E._items(js):
            info[int(x.get("id") or 0)] = x
    entry = {"id": ST.new_entry_id(), "time": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": "create", "rollback_of": None,
             "key": key, "category": (cat.get("names") or {}).get(key, {}).get("type") or key,
             "attr_id": CREATE, "attr_name": CREATE_ATTR["name"], "items": [], "demo": bool(profile.get("demo")),
             "group": group, "model": str(model or "").strip()}
    send = []
    for it in items:
        src = raw.get(int(it["src_pid"]))
        e = {"pid": 0, "src_pid": int(it["src_pid"]), "offer_id": it["new_offer"].strip(), "sku": "",
             "name": (src or {}).get("name") or "", "old": [{"dictionary_value_id": 0, "value": "копия " + str((src or {}).get("offer_id") or it["src_pid"])}],
             "new": [{"dictionary_value_id": 0, "value": f"{it['vol_t']} · {str(model or '').strip()}".strip(" ·")}],
             "status": "wait", "error": ""}
        if not src:
            e.update(status="failed", error="карточка-образец не прочиталась из Озона")
        else:
            send.append(build_item(src, info.get(int(it["src_pid"])), it, vol_attr, model_attr, model))
        entry["items"].append(e)
    ST.save_entry(pid, entry)
    if not send:
        raise OzonError("Не прочиталась ни одна карточка-образец")
    progress(f"Создаю {len(send)} карточек…")
    try:
        with E.part(progress, 0.15, 0.85):
            res = _import(c, send, progress)
    except OzonError as ex:
        for e in entry["items"]:
            if e["status"] == "wait":
                e.update(status="failed", error=str(ex))
        ST.save_entry(pid, entry)
        raise
    made = []
    for e in entry["items"]:
        if e["status"] != "wait":
            continue
        st, err, npid = res.get(e["offer_id"], ("failed", "нет в ответе Озона", 0))
        e.update(status=st, error=err, pid=npid)
        if npid:
            made.append(e)
    ST.save_entry(pid, entry)
    if made:
        remember_group(profile, made, group)
    if made and barcodes:
        with E.part(progress, 0.85, 0.93):
            _barcodes(c, [e["pid"] for e in made], progress)
    if made:
        with E.part(progress, 0.93, 1.0):
            _add_to_catalog(pid, c, [e["pid"] for e in made], profile, key, group, progress)
        for e in made:
            p = next((q for q in E.catalog(pid)["products"] if q["id"] == e["pid"]), None)
            if p and p.get("sku"):
                e["sku"] = p["sku"]
        ST.save_entry(pid, entry)
    ok = sum(1 for e in entry["items"] if e["status"] == "ok")
    progress(f"Готово: создано {ok} из {len(entry['items'])} карточек, группа «{group}»")
    return {"entry": entry["id"], "ok": ok, "total": len(entry["items"]), "group": group,
            "items": [{"offer_id": e["offer_id"], "product_id": e["pid"], "sku": e.get("sku") or "", "status": e["status"],
                       "error": e["error"], "actual": act.get(e["src_pid"], ""), "vol": vol.get(e["offer_id"], "")}
                      for e in entry["items"]]}


def _barcodes(client, ids, progress):
    """Штрихкоды Озона для новых карточек (/v1/barcode/generate). Не вышло — не страшно: можно и в кабинете."""
    for i in range(0, len(ids), BARCODE_CHUNK):
        try:
            js = client.post("/v1/barcode/generate", {"product_ids": [str(x) for x in ids[i:i + BARCODE_CHUNK]]})
            errs = (js.get("errors") or []) if isinstance(js, dict) else []
            if errs:
                progress("Штрихкоды: Озон ответил — " + "; ".join(str(e.get("error") or e.get("message") or e)
                                                                   for e in errs[:3] if isinstance(e, dict) or e))
        except OzonError as e:
            progress(f"Штрихкоды не созданы ({e}) — их можно создать в кабинете Озона")
            return
    progress(f"Штрихкоды Озона созданы для {len(ids)} карточек")


def _add_to_catalog(pid, client, ids, profile, key, group, progress):
    """Новые карточки — сразу в снимок товаров (объёмы заняты, партия видна до следующей загрузки)."""
    try:
        prods = E.read_attributes(client, {"product_id": [str(x) for x in ids], "visibility": "ALL"})
        info = E.read_info(client, ids)
    except OzonError as e:
        progress(f"Новые карточки не прочитались ({e}) — нажмите «Загрузить товары»")
        return
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with ST._LOCK:
        cat = E.catalog(pid)
        have = {p["id"] for p in cat["products"]}
        for p in prods:
            i = info.get(p["id"]) or {}
            p["created_at"] = i.get("created_at") or now
            p["sku"] = p["sku"] or i.get("sku") or ""
            p["archived"] = i.get("archived", False)
            if p["id"] not in have:
                cat["products"].append(p)
        ST.save(pid, "catalog.json", cat)
    if profile.get("demo") and not profile.get("ozon_data_db"):      # демо без базы: своя партия с этим именем
        bid = "m:" + time.strftime("%Y%m%d%H%M%S")

        def fn(q):
            c = q["cats"].setdefault(key, {})
            ov = c.setdefault("overrides", {})
            for x in ids:
                ov[str(x)] = bid
            c.setdefault("batch_names", {})[bid] = group
        ST.update_profile(pid, fn)


def archive(pid, eid, progress):
    """«Откатить» создание: новые карточки — в архив (/v1/product/archive). Удалить их можно в кабинете."""
    e = ST.load_entry(pid, eid)
    if not e:
        raise OzonError("Нет такой записи журнала")
    ids = [it["pid"] for it in e["items"] if it.get("pid") and it["status"] in ("ok", "pending")]
    if not ids:
        raise OzonError("Нет созданных карточек")
    c = E.make_client(ST.get_profile(pid))
    entry = {"id": ST.new_entry_id(), "time": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": "rollback", "rollback_of": eid,
             "key": e["key"], "category": e.get("category"), "attr_id": CREATE, "attr_name": "Новые карточки — в архив",
             "items": [], "demo": e.get("demo")}
    for i in range(0, len(ids), 100):
        part = ids[i:i + 100]
        try:
            c.post("/v1/product/archive", {"product_id": [str(x) for x in part]})
            st, err = "ok", ""
        except OzonError as ex:
            st, err = "failed", str(ex)
        for it in e["items"]:
            if it.get("pid") in part:
                entry["items"].append(dict(it, old=it["new"], new=[{"dictionary_value_id": 0, "value": "в архиве"}],
                                           status=st, error=err))
        E.tick(progress, f"В архив: {min(i + 100, len(ids))} из {len(ids)}", min(i + 100, len(ids)), len(ids))
    ST.save_entry(pid, entry)
    with ST._LOCK:
        cat = E.catalog(pid)
        done = {it["pid"] for it in entry["items"] if it["status"] == "ok"}
        for p in cat["products"]:
            if p["id"] in done:
                p["archived"] = True
        ST.save(pid, "catalog.json", cat)
    e["rolled_back"] = entry["id"]
    ST.save_entry(pid, e)
    ok = sum(1 for it in entry["items"] if it["status"] == "ok")
    progress(f"В архиве: {ok} из {len(ids)}")
    return {"entry": entry["id"], "ok": ok, "total": len(ids)}


def verify(pid, eid, progress):
    """«Сверить с Озоном» для созданных карточек: есть ли они в Озоне (по артикулу), их ID и SKU."""
    e = ST.load_entry(pid, eid)
    if not e:
        raise OzonError("Нет такой записи журнала")
    c = E.make_client(ST.get_profile(pid))
    offers = [it["offer_id"] for it in e["items"]]
    found = {}
    for i in range(0, len(offers), 1000):
        js = c.post("/v3/product/info/list", {"offer_id": offers[i:i + 1000]})
        for x in E._items(js):
            sku = x.get("sku") or next((s.get("sku") for s in x.get("sources") or [] if s.get("sku")), "")
            found[str(x.get("offer_id"))] = (int(x.get("id") or 0), str(sku or ""))
    same = 0
    for it in e["items"]:
        if it["offer_id"] in found:
            same += 1
            it["pid"], sku = found[it["offer_id"]]
            it["sku"] = sku or it.get("sku") or ""
            it["now"] = "есть в Озоне" + (f", SKU {it['sku']}" if it["sku"] else ", SKU ещё нет")
            if it["status"] in ("pending", "failed", "wait"):
                it.update(status="ok", error="")
        else:
            it["now"] = "нет в Озоне"
            if it["status"] == "ok":
                it["error"] = "карточки нет в Озоне"
    e["verified"] = time.strftime("%Y-%m-%d %H:%M:%S")
    ST.save_entry(pid, e)
    made = [it for it in e["items"] if it.get("pid") and it["status"] == "ok"]
    if made and e.get("group"):
        known = {(x.get("offer_id"), x.get("product_id")) for x in load_groups()["items"]}
        new = [it for it in made if (it["offer_id"], it["pid"]) not in known]
        if new:
            remember_group(ST.get_profile(pid), new, e["group"])
    progress(f"Есть в Озоне: {same} из {len(e['items'])}")
    return {"same": same, "total": len(e["items"])}


# ------------------------------------------------------------------ команда из «Поставок» (1.14.0)
def find_profile(client_id=None, shop=None):
    """Магазин этой программы для запроса «Поставок»: по Client-Id (настоящий), иначе по id магазина."""
    cid = str(client_id or "").strip()
    profs = ST.load_profiles()["profiles"]
    hit = [p for p in profs if cid and str(p.get("client_id") or "").strip() == cid and not p.get("demo")]
    hit = hit or [p for p in profs if shop and p["id"] == shop]
    if not hit:
        raise OzonError(f"В «Характеристиках Ozon» нет магазина с Client-Id {cid or '—'} — добавьте его там")
    return hit[0]


def key_of_sku(pid, skus):
    """Категория по SKU / артикулу / ID товара прошлой партии."""
    want = {str(x).strip() for x in skus or [] if str(x).strip()}
    for p in E.catalog(pid)["products"]:
        if str(p.get("sku") or "") in want or str(p["id"]) in want or p["offer_id"] in want:
            return E.cat_key(p)
    raise OzonError("Товаров прошлой партии нет среди карточек «Характеристик» — нажмите там «Загрузить товары»")


def ext_create(pid, skus, vols, prices, progress, reload=True):
    """«Поставки» → новая партия по категории товаров skus: черновик по умолчанию (артикул + «0», свободные объёмы,
    модель и группа + 1), только объёмы vols («64 ГБ»; пусто — все), цены prices {объём: цена} — если заданы.
    Перед этим перечитывает товары из Озона (занятые объёмы и артикулы — свежие)."""
    if reload:
        with E.part(progress, 0.0, 0.4):
            E.load_catalog(pid, progress)
    key = key_of_sku(pid, skus)
    d = draft(pid, key)
    def gb(t):                              # объём одной меркой: «1 ТБ» = «1024 ГБ» (1.14.1)
        v = VO.parse(t or "")
        return round(VO.size(v)) if v else None
    want = {gb(v) for v in vols or [] if gb(v)}
    pr = {gb(k): v for k, v in (prices or {}).items() if gb(k)}
    items = []
    for it in d["items"]:
        k = gb(it["actual"])
        if want and k not in want:
            continue
        if not it["vol"]:
            raise OzonError(f"Для {it['actual']} нет свободного объёма — выберите вручную в «Характеристиках»")
        items.append({"src_pid": it["src_pid"], "new_offer": it["new_offer"], "vol_t": it["vol"]["t"],
                      "vol_id": it["vol"]["id"], "price": str(pr.get(k) or it["price"] or ""),
                      "old_price": str(it["old_price"] or ""), "min_price": str(it["min_price"] or "")})
    missing = want - {gb(it["actual"]) for it in d["items"]}
    if missing:
        names = [v for v in vols if gb(v) in missing]
        raise OzonError("В прошлой партии нет объёмов: " + ", ".join(names) +
                        " (есть: " + ", ".join(it["actual"] or "?" for it in d["items"]) + ")")
    for it in items:                        # «0 ₽» Озон не примет, а зачёркнутая должна быть выше цены
        try:
            if it["old_price"] and float(it["old_price"]) <= float(it["price"]):
                it["old_price"] = ""
        except ValueError:
            pass
    with E.part(progress, 0.4 if reload else 0.0, 1.0):
        # нет модели или имени группы у прошлой партии — берём одно для другого, иначе «Партия ДД.ММ.ГГГГ»
        name = d["group"] or d["model"] or "Партия " + time.strftime("%d.%m.%Y")
        model = (d["model"] or name) if d["model_attr"] else ""
        r = create(pid, key, items, model, d["group"] or name, True, progress)
    r.update(model=model, key=key, source=d["source"])
    return r
