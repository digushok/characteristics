"""Характеристики Ozon. Запуск: python app.py

Windows (.exe): открывает в браузере http://127.0.0.1:8775, работает только на этом компьютере.
Сервер (Docker): переменная OZON_CHARS_SERVER=1 — слушает HOST:PORT для всех, без браузера
и без кнопок «Открыть папку» и «Закрыть программу».
"""
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import adalerts
import engine as E
import extprices as XP
import newbatch as NB
import statdb as SD
import storage as ST
import tls
import version as V
import volumes as VO
from ozon_api import OzonError
from version import CHANGES, RELEASE_DATE, REPO, VERSION

ROOT = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(ROOT, "static")
SERVER_MODE = os.environ.get("OZON_CHARS_SERVER", "").lower() in ("1", "true", "yes")
COOKIE = "chars_shop"
APP_ID = "ozon-characteristics"


def _pid():
    return ST.get_profile()["id"]


def pub_profile(p):
    q = {k: v for k, v in p.items() if k != "api_key"}
    q["api_key_set"] = bool(p.get("api_key"))
    return q


# ------------------------------------------------------------------ магазины
def api_state(_):
    d = ST.load_profiles()
    p = ST.get_profile()
    cat = E.catalog(p["id"])
    return {
        "version": {"version": VERSION, "date": RELEASE_DATE, "changes": CHANGES[:15], "repo": REPO},
        "server": SERVER_MODE, "data_dir": ST.DATA,
        "profile": pub_profile(p),
        "profiles": [{"id": q["id"], "name": q["name"], "demo": q.get("demo")} for q in d["profiles"]],
        "catalog": {"loaded_at": cat.get("loaded_at"), "count": len(cat["products"]), "categories": E.categories(cat)},
        "busy": E.busy(),
    }


def api_profile_save(b):
    def fn(p):
        for k in ("name", "client_id", "ozon_data_db", "ozon_data_shop"):
            if k in b:
                p[k] = str(b[k]).strip()
        if b.get("api_key"):
            p["api_key"] = str(b["api_key"]).strip()
        if "demo" in b:
            p["demo"] = bool(b["demo"])
    ST.update_profile(_pid(), fn)
    return {"ok": True}


def api_profile_new(b):
    name = str(b.get("name") or "").strip() or ("Демо-магазин" if b.get("demo") else "Магазин")
    p = ST.new_profile(name, demo=b.get("demo"))
    return {"id": p["id"]}


def api_profile_select(b):
    ST.set_active(b.get("id"))
    return {"ok": True}


def api_profile_delete(b):
    ST.delete_profile(b.get("id"))
    ST.set_current(ST.load_profiles()["active"])
    return {"ok": True}


def api_check(_):
    r = E.roles(E.make_client(ST.get_profile()))
    names = [x["name"] for x in r["roles"]]
    methods = {m for x in r["roles"] for m in x["methods"]}
    need = ["/v4/product/info/attributes", "/v1/product/attributes/update", "/v1/description-category/attribute/values"]
    missing = [m for m in need if methods and m not in methods]
    return {"roles": names, "expires_at": r.get("expires_at"), "missing": missing}


def api_settings_save(b):
    s = b.get("settings") or {}

    def fn(p):
        cur = dict(p["settings"])
        if isinstance(s.get("units"), list):
            cur["units"] = [u for u in s["units"] if u in VO.UNITS]
        if isinstance(s.get("units_off"), list):
            cur["units_off"] = [u for u in s["units_off"] if u in VO.UNITS]
        if "same_number_first" in s:
            cur["same_number_first"] = bool(s["same_number_first"])
        for k, lo, hi in (("max_error", 0, 100), ("batch_hours", 1, 24 * 30), ("batch_max", 1, 50)):
            if k in s:
                try:
                    cur[k] = max(lo, min(hi, int(float(s[k]))))
                except (TypeError, ValueError):
                    pass
        p["settings"] = VO.settings_of(cur)
        if isinstance(b.get("menu_attrs"), list):
            seen, menu = set(), []
            for n in b["menu_attrs"]:
                n = E.norm_text(n)
                if n and n.lower() not in seen:
                    seen.add(n.lower())
                    menu.append(n)
            p["menu_attrs"] = menu
        if "never" in b:
            codes = re.split(r"[\s,;]+", str(b["never"]))
            p["never"] = sorted({c.strip() for c in codes if c.strip()})
    p = ST.update_profile(_pid(), fn)
    return {"settings": p["settings"], "never": p["never"], "menu_attrs": p["menu_attrs"]}


def api_never(b):
    """Добавить или убрать товары из списка «Не трогать» (по SKU, иначе по ID товара)."""
    codes = [str(c).strip() for c in b.get("codes") or [] if str(c).strip()]

    def fn(p):
        cur = set(p["never"])
        if b.get("on"):
            cur |= set(codes)
        else:
            cur -= set(codes)
            # убрать и по другим кодам того же товара
            cat = E.catalog(p["id"])
            for pr in cat["products"]:
                if str(pr.get("sku")) in codes or str(pr["id"]) in codes:
                    cur -= {str(pr["id"]), str(pr.get("sku")), pr["offer_id"]}
        p["never"] = sorted(cur)
    p = ST.update_profile(_pid(), fn)
    return {"never": p["never"]}


# ------------------------------------------------------------------ каталог и категории
def _job_view(j):
    out = {k: j[k] for k in ("id", "title", "state", "log", "result", "error")}
    out["pct"] = round(j.get("pct", 0.0), 1)
    out["elapsed"] = round(time.time() - j["started"], 1)
    return out


def api_job(b):
    j = E.JOBS.get(b.get("id"))
    if not j:
        raise OzonError("Задача не найдена — возможно, программа была перезапущена")
    return _job_view(j)


def _no_busy():
    if E.busy():
        raise OzonError("Программа ещё выполняет предыдущее действие — дождитесь окончания")


def api_catalog_load(_):
    _no_busy()
    pid = _pid()
    return {"job": E.start_job("Загрузка товаров", lambda pr: _catalog_summary(E.load_catalog(pid, pr)))}


def _catalog_summary(cat):
    return {"count": len(cat["products"]), "loaded_at": cat["loaded_at"]}


def api_category_attrs(b):
    pid = _pid()
    key = str(b.get("key") or "")
    attrs = E.attributes(pid, key, refresh=bool(b.get("refresh")))
    chosen = (ST.get_profile(pid)["cats"].get(key) or {}).get("attr_id") or E.guess_attribute(attrs)
    model = next((a["id"] for a in attrs if E.is_model(a)), None)
    top, rest = E.menu_order(attrs, ST.get_profile(pid).get("menu_attrs"))
    return {"attrs": top + rest, "menu": [a["id"] for a in top], "chosen": chosen,
            "vol_id": E.guess_attribute(attrs), "model_id": model}


def api_attr_names(_):
    """Названия характеристик загруженных категорий — подсказки для списка меню в «Настройках»."""
    return {"names": E.known_attr_names(_pid())}


def api_category_view(b):
    pid = _pid()
    key, aid = str(b.get("key") or ""), b.get("attr_id")
    if not aid:
        raise OzonError("Выберите характеристику")

    def fn(p):
        p["cats"].setdefault(key, {})["attr_id"] = int(aid)
    if not b.get("peek"):            # peek — для окна «Изменить партию»: выбранную характеристику не запоминаем
        ST.update_profile(pid, fn)
    return E.category_view(pid, key, aid, refresh_dict=bool(b.get("refresh")))


def api_stat_shops(b):
    """Магазины базы «Статистики Ozon» и какой выбран для этого магазина (путь — из запроса или из настроек)."""
    p = dict(ST.get_profile())
    if "path" in b:
        p["ozon_data_db"] = str(b.get("path") or "").strip()
    path = SD.db_path(p)
    try:
        shop, shops = SD.pick_shop(path, p)
    except SD.StatError as e:
        try:
            shops = SD.shops_of(path)
        except SD.StatError:
            shops = []
        return {"path": path, "shops": shops, "shop": "", "error": str(e)}
    return {"path": path, "shops": shops, "shop": shop, "error": ""}


def api_batch_move(b):
    """Перенести товары в другую партию (только демо-магазин: у настоящего партии — из «Статистики Ozon»)."""
    pid = _pid()
    p = ST.get_profile()
    if not (p.get("demo") and not p.get("ozon_data_db")):
        raise OzonError("Партии берутся из «Статистики Ozon» — поправьте группу SKU там (вкладка «Группы SKU»)")
    key, target = str(b.get("key") or ""), str(b.get("target") or "")
    pids = [int(x) for x in b.get("pids") or []]
    if target == "new":
        target = "m:" + time.strftime("%Y%m%d%H%M%S")

    def fn(p):
        ov = p["cats"].setdefault(key, {}).setdefault("overrides", {})
        for x in pids:
            if target:
                ov[str(x)] = target
            else:
                ov.pop(str(x), None)
    ST.update_profile(pid, fn)
    return {"ok": True}


def api_batch_hide(b):
    """Скрыть партию со страницы категории (или вернуть). Её товары не меняются, а значения считаются занятыми."""
    pid = _pid()
    key, bid = str(b.get("key") or ""), str(b.get("batch") or "")
    if not bid:
        raise OzonError("Не указана партия")

    def fn(p):
        c = p["cats"].setdefault(key, {})
        cur = [x for x in c.get("hidden") or [] if x != bid]
        if b.get("on", True):
            cur.append(bid)
        c["hidden"] = cur
    p = ST.update_profile(pid, fn)
    return {"hidden": p["cats"][key]["hidden"]}


def _attr(pid, key, aid):
    a = next((a for a in E.attributes(pid, key) if a["id"] == int(aid)), None)
    if not a:
        raise OzonError("Нет такой характеристики")
    return a


def api_apply(b):
    """changes: [{pid, t (текст), id (значение справочника или 0)}]."""
    _no_busy()
    pid = _pid()
    key, attr = str(b.get("key") or ""), _attr(pid, str(b.get("key") or ""), b.get("attr_id"))
    changes = []
    for ch in b.get("changes") or []:
        t, vid = E.norm_text(ch.get("t")), int(ch.get("id") or 0)
        if attr["dictionary_id"] and not vid:
            raise OzonError(f"Значение «{t}» не из справочника Озона")
        changes.append({"pid": int(ch["pid"]), "values": [{"dictionary_value_id": vid, "value": t}]})
    if not changes:
        raise OzonError("Нет изменений")
    return {"job": E.start_job("Изменение характеристик", lambda pr: E.apply_changes(pid, key, attr, changes, pr))}


def _changes(attr, items):
    changes = []
    for ch in items or []:
        t, vid = E.norm_text(ch.get("t")), int(ch.get("id") or 0)
        if attr["dictionary_id"] and not vid:
            raise OzonError(f"Значение «{t}» не из справочника Озона")
        changes.append({"pid": int(ch["pid"]), "values": [{"dictionary_value_id": vid, "value": t}]})
    return changes


def api_apply_many(b):
    """Партия целиком: несколько характеристик (объём и модель) одной задачей — parts: [{attr_id, changes}].
    Каждая характеристика — своя запись журнала (откат по отдельности)."""
    _no_busy()
    pid = _pid()
    key = str(b.get("key") or "")
    parts = [(_attr(pid, key, x.get("attr_id")), _changes(_attr(pid, key, x.get("attr_id")), x.get("changes")))
             for x in b.get("parts") or []]
    parts = [(a, ch) for a, ch in parts if ch]
    if not parts:
        raise OzonError("Нет изменений")

    def run(pr):
        out = {"ok": 0, "total": 0, "entry": None, "entries": []}
        for k, (a, ch) in enumerate(parts):
            with E.part(pr, k / len(parts), (k + 1) / len(parts)):
                r = E.apply_changes(pid, key, a, ch, pr)
            out["ok"] += r["ok"]
            out["total"] += r["total"]
            out["entries"].append(r["entry"])
            out["entry"] = out["entry"] or r["entry"]
        return out
    return {"job": E.start_job("Изменение партии", run)}


def api_offers(b):
    """Смена артикулов: changes [{pid, new}]; check — только проверить (ошибки без записи)."""
    pid = _pid()
    key = str(b.get("key") or "")
    changes = [{"pid": int(c["pid"]), "new": E.norm_text(c.get("new"))} for c in b.get("changes") or []]
    if not changes:
        raise OzonError("Нет изменений")
    if b.get("check"):
        return {"errors": E.check_offers(pid, changes)}
    _no_busy()
    return {"job": E.start_job("Смена артикулов", lambda pr: E.change_offers(pid, key, changes, pr))}


def api_text_value(b):
    """Своё значение текстовой характеристики («Название модели»): добавить в список выбора или убрать.
    Хранится у магазина по номеру характеристики — общее для всех категорий."""
    pid = _pid()
    aid, t = str(int(b.get("attr_id") or 0)), E.norm_text(b.get("t"))
    if not t:
        raise OzonError("Пустое значение")
    if int(aid) in E.PRICE_BY_ID:
        n = E.price_text(t.replace("₽", "").replace("р", ""))
        if not n:
            raise OzonError(f"«{t}» — не цена: впишите число больше нуля, например 1299")
        t = n
    if len(t) > 500:
        raise OzonError("Слишком длинное значение")
    k = VO.value_key(t)

    def fn(p):
        tv = p.setdefault("text_values", {})
        cur = [x for x in tv.get(aid) or [] if VO.value_key(x) != k]
        if b.get("on", True):
            cur.append(t)
        tv[aid] = cur
    ST.update_profile(pid, fn)
    return {"k": k, "t": t}


# ------------------------------------------------------------------ новая партия (1.13.0)
def _nb_items(b):
    out = []
    for it in b.get("items") or []:
        out.append({"src_pid": int(it["src_pid"]), "new_offer": E.norm_text(it.get("new_offer")),
                    "vol_t": E.norm_text(it.get("vol_t")), "vol_id": int(it.get("vol_id") or 0),
                    "price": str(it.get("price") or "").strip(), "old_price": str(it.get("old_price") or "").strip(),
                    "min_price": str(it.get("min_price") or "").strip()})
    return out


def api_newbatch_draft(b):
    """Черновик «+ Новая партия» по самой свежей партии категории."""
    return NB.draft(_pid(), str(b.get("key") or ""))


def api_newbatch_create(b):
    """Создать карточки новой партии; check — только проверить (ошибки без записи)."""
    pid = _pid()
    key = str(b.get("key") or "")
    items, model, group = _nb_items(b), E.norm_text(b.get("model")), E.norm_text(b.get("group"))
    if b.get("check"):
        attrs = E.attributes(pid, key)
        va, ma = E.guess_attribute(attrs), next((a["id"] for a in attrs if E.is_model(a)), None)
        for it in items:
            it["vol_attr"], it["model_attr"] = va, ma
        errs = NB.check(pid, key, items, model)
        if not group and not model:
            errs.append("Укажите имя группы для «Статистики Ozon»")
        return {"errors": errs}
    _no_busy()
    return {"job": E.start_job("Новая партия", lambda pr: NB.create(pid, key, items, model, group,
                                                                    True, pr))}


# ------------------------------------------------------------------ команды из «Поставок» (1.14.0)
# На сервере «Поставки» и «Характеристики» в общей сети Docker «ozon» (server/compose.yml): http://characteristics:8775.
def api_ext_ping(_):
    return {"app": APP_ID, "version": VERSION}


def api_ext_newbatch(b):
    """Создать новую партию по прошлой: {client_id, skus (SKU прошлой партии), vols: ["64 ГБ"], prices: {"64 ГБ": 1999}}
    → {job}. Ход и итог — /api/ext/job."""
    p = NB.find_profile(b.get("client_id"), b.get("shop"))
    _no_busy()
    skus, vols, prices = list(b.get("skus") or []), list(b.get("vols") or []), dict(b.get("prices") or {})
    return {"job": E.start_job("Новая партия из «Поставок»",
                               lambda pr: NB.ext_create(p["id"], skus, vols, prices, pr, reload=b.get("reload", True)))}


def api_ext_prices(b):
    """Поставить цены из вкладки «Цены»: {client_id, items: [{sku, from, to}]} → {job}. Ход и итог — /api/ext/job."""
    p = NB.find_profile(b.get("client_id"), b.get("shop"))
    items = list(b.get("items") or [])
    XP.wanted(items)
    _no_busy()
    return {"job": E.start_job("Цены из «Поставок»", lambda pr: XP.apply(p["id"], items, pr))}


def api_ext_job(b):
    j = E.JOBS.get(str(b.get("id") or ""))
    if not j:
        raise OzonError("Нет такой задачи (программа перезапускалась?)")
    return {k: j.get(k) for k in ("id", "title", "state", "result", "error", "pct")} | {"log": j["log"][-20:]}


# ------------------------------------------------------------------ журнал
def _entry_short(e):
    cnt = {}
    for it in e["items"]:
        cnt[it["status"]] = cnt.get(it["status"], 0) + 1
    return {k: e.get(k) for k in ("id", "time", "kind", "category", "attr_name", "rolled_back", "rollback_of", "demo", "verified")} | {
        "count": len(e["items"]), "stat": cnt}


def api_journal(_):
    return {"items": [_entry_short(e) for e in ST.list_entries(_pid())[:300]]}


def api_journal_get(b):
    e = ST.load_entry(_pid(), b.get("id"))
    if not e:
        raise OzonError("Запись не найдена")
    return e


def api_journal_rollback(b):
    _no_busy()
    pid, eid = _pid(), b.get("id")
    return {"job": E.start_job("Откат", lambda pr: E.rollback(pid, eid, pr))}


def api_journal_verify(b):
    _no_busy()
    pid, eid = _pid(), b.get("id")
    return {"job": E.start_job("Сверка с Озоном", lambda pr: E.verify(pid, eid, pr))}


# ------------------------------------------------------------------ прочее
def _local_only():
    if SERVER_MODE:
        raise OzonError("На сервере это недоступно")


def api_open(_):
    _local_only()
    os.makedirs(ST.DATA, exist_ok=True)
    if sys.platform.startswith("win"):
        os.startfile(ST.DATA)          # noqa
    elif sys.platform == "darwin":
        subprocess.Popen(["open", ST.DATA])
    else:
        subprocess.Popen(["xdg-open", ST.DATA])
    return {"ok": True}


def api_export(_):
    d = ST.load_profiles()
    return {"app": APP_ID, "exported": time.strftime("%Y-%m-%d %H:%M"), "profiles": d["profiles"], "active": d["active"]}


def api_import(b):
    data = b.get("data") or {}
    profiles = data.get("profiles")
    if data.get("app") != APP_ID or not isinstance(profiles, list) or not profiles:
        raise OzonError("Это не файл настроек программы «Характеристики Ozon»")
    d = ST.load_profiles()
    by_id = {p["id"]: i for i, p in enumerate(d["profiles"])}
    for p in profiles:
        if p.get("id") in by_id:
            d["profiles"][by_id[p["id"]]] = p
        else:
            d["profiles"].append(p)
    d["profiles"] = [p for p in d["profiles"] if p.get("api_key") or p.get("demo") or p.get("client_id")
                     or p["id"] in {x["id"] for x in profiles}]
    if d["active"] not in {p["id"] for p in d["profiles"]}:
        d["active"] = profiles[0]["id"]
    ST.save_profiles(d)
    ST.set_current(d["active"])
    return {"imported": len(profiles)}


_UPD = {"at": 0, "res": None}


def api_update(b):
    """Есть ли на GitHub версия новее."""
    if _UPD["res"] and time.time() - _UPD["at"] < 600 and not b.get("force"):
        return _UPD["res"]
    url = f"https://api.github.com/repos/{REPO}/releases/latest"
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": APP_ID})
        with urllib.request.urlopen(req, timeout=6, context=tls.context()) as r:
            js = json.loads(r.read().decode("utf-8"))
        latest = js.get("tag_name") or js.get("name") or ""
        asset = next((a.get("browser_download_url") for a in js.get("assets") or []
                      if str(a.get("name", "")).lower().endswith((".zip", ".exe"))), None)
        res = {"ok": True, "latest": latest.lstrip("vV"), "newer": V.parse(latest) > V.parse(VERSION),
               "url": asset or js.get("html_url"), "page": js.get("html_url")}
    except urllib.error.HTTPError as e:
        res = {"ok": False, "error": "выпусков пока нет" if e.code == 404 else f"GitHub ответил {e.code}"}
    except Exception:
        res = {"ok": False, "error": "нет связи с GitHub"}
    _UPD.update(at=time.time(), res=res)
    return res


def api_ping(_):
    return {"app": APP_ID, "version": VERSION}


def api_quit(_):
    _local_only()
    if E.busy():
        raise OzonError("Сейчас идёт изменение характеристик — дождитесь окончания")
    threading.Timer(0.3, lambda: SERVER and SERVER.shutdown()).start()
    return {"ok": True}


ROUTES = {
    "/api/state": api_state,
    "/api/profile/save": api_profile_save,
    "/api/profile/new": api_profile_new,
    "/api/profile/select": api_profile_select,
    "/api/profile/delete": api_profile_delete,
    "/api/check": api_check,
    "/api/settings/save": api_settings_save,
    "/api/never": api_never,
    "/api/job": api_job,
    "/api/catalog/load": api_catalog_load,
    "/api/category/attrs": api_category_attrs,
    "/api/category/view": api_category_view,
    "/api/attr_names": api_attr_names,
    "/api/batch/move": api_batch_move,
    "/api/batch/hide": api_batch_hide,
    "/api/stat/shops": api_stat_shops,
    "/api/apply": api_apply,
    "/api/apply_many": api_apply_many,
    "/api/offers": api_offers,
    "/api/newbatch/draft": api_newbatch_draft,
    "/api/newbatch/create": api_newbatch_create,
    "/api/ext/ping": api_ext_ping,
    "/api/ext/newbatch": api_ext_newbatch,
    "/api/ext/prices": api_ext_prices,
    "/api/ext/job": api_ext_job,
    "/api/text/value": api_text_value,
    "/api/journal": api_journal,
    "/api/journal/get": api_journal_get,
    "/api/journal/rollback": api_journal_rollback,
    "/api/journal/verify": api_journal_verify,
    "/api/open": api_open,
    "/api/import": api_import,
    "/api/update": api_update,
    "/api/ping": api_ping,
    "/api/quit": api_quit,
}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, data, ctype="application/json; charset=utf-8", extra=None):
        if not isinstance(data, (bytes, bytearray)):
            data = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _shop_from_cookie(self):
        """Магазин запроса. Вкладка передаёт свой магазин (заголовок X-Shop, у ссылок — ?shop=): в двух вкладках
        одного браузера могут быть открыты разные магазины, и изменения уходят в тот, что видно на экране.
        Нет — выбранный в этом браузере (cookie)."""
        pid = None
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE and re.fullmatch(r"[0-9a-zA-Z_-]{1,40}", v):
                pid = v
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("shop", [""])[0]
        for v in (self.headers.get("X-Shop") or "", q):
            if re.fullmatch(r"[0-9a-zA-Z_-]{1,40}", v):
                pid = v
                break
        ST.set_current(pid)
        return pid

    def do_GET(self):
        self._shop_from_cookie()
        path = urllib.parse.unquote(urllib.parse.urlparse(self.path).path)
        if path == "/export":
            data = json.dumps(api_export({}), ensure_ascii=False, indent=1).encode("utf-8")
            name = urllib.parse.quote(f"Характеристики Ozon — настройки {time.strftime('%Y-%m-%d')}.json")
            return self._send(200, data, "application/json; charset=utf-8",
                              {"Content-Disposition": f"attachment; filename=\"chars-settings.json\"; filename*=UTF-8''{name}"})
        if path == "/api/ad_alerts":       # плашка о росте расхода на рекламу (alerts.json «Статистики Ozon»)
            return self._send(200, adalerts.load(adalerts.path_near(SD.db_path(ST.get_profile()))))
        if path in ("/", ""):
            path = "/index.html"
        full = os.path.realpath(os.path.join(STATIC, path.lstrip("/")))
        if not full.startswith(os.path.realpath(STATIC)) or not os.path.isfile(full):
            return self._send(404, {"error": "not found"})
        ctype = ("application/manifest+json" if full.endswith(".webmanifest")
                 else mimetypes.guess_type(full)[0] or "application/octet-stream")
        if ctype.startswith("text/") or ctype.endswith("javascript") or ctype.endswith("json"):
            ctype += "; charset=utf-8"
        with open(full, "rb") as f:
            self._send(200, f.read(), ctype)

    def do_POST(self):
        fn = ROUTES.get(urllib.parse.urlparse(self.path).path)
        if not fn:
            return self._send(404, {"error": "нет такого метода"})
        n = int(self.headers.get("Content-Length") or 0)
        before = self._shop_from_cookie()
        try:
            body = json.loads(self.rfile.read(n).decode("utf-8") or "{}") if n else {}
            res = fn(body)
            extra = None
            if ST.current() and ST.current() != before:
                extra = {"Set-Cookie": f"{COOKIE}={ST.current()}; Path=/; Max-Age=31536000; SameSite=Lax"}
            self._send(200, res, extra=extra)
        except OzonError as e:
            self._send(400, {"error": str(e)})
        except Exception as e:
            traceback.print_exc()
            self._send(500, {"error": f"Внутренняя ошибка: {e}"})


def _call(port, path, timeout=3):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def already_running(port):
    """True, если на порту уже работает эта же версия. Старую версию просим закрыться."""
    try:
        info = _call(port, "/api/ping", 2)
    except Exception:
        return False
    if info.get("app") != APP_ID:
        return False
    if info.get("version") == VERSION:
        return True
    try:
        _call(port, "/api/quit", 5)
    except Exception:
        return True
    for _ in range(40):
        time.sleep(0.25)
        try:
            _call(port, "/api/ping", 1)
        except Exception:
            return False
    return True


SERVER = None


def main():
    global SERVER
    port = int(os.environ.get("PORT") or 8775)
    os.makedirs(ST.DATA, exist_ok=True)
    if SERVER_MODE:
        import signal

        def stop(*_):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, stop)
        host = os.environ.get("HOST") or "0.0.0.0"
        SERVER = ThreadingHTTPServer((host, port), H)
        SERVER.daemon_threads = True
        print(f"Характеристики Ozon {VERSION} (сервер): http://{host}:{port}/, данные: {ST.DATA}", flush=True)
        try:
            SERVER.serve_forever()
        except KeyboardInterrupt:
            pass
        return
    if getattr(sys, "frozen", False):
        log = open(os.path.join(ST.DATA, "program.log"), "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log
    if already_running(port):
        webbrowser.open(f"http://127.0.0.1:{port}/")
        return
    srv = None
    for p in range(port, port + 20):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", p), H)
            port = p
            break
        except OSError:
            continue
    if not srv:
        print("Не удалось занять порт")
        sys.exit(1)
    srv.daemon_threads = True
    url = f"http://127.0.0.1:{port}/"
    print(f"Характеристики Ozon {VERSION}: {url}")
    if not os.environ.get("NO_BROWSER"):
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    SERVER = srv
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
