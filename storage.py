"""Хранение: магазины и их настройки, снимок товаров из Озона, справочники, журнал изменений.

Программа (.exe) хранит данные в %APPDATA%\\Характеристики Ozon\\data — замена .exe их не стирает.
На сервере — в папке из переменной OZON_CHARS_DATA.
"""
import copy
import json
import os
import sys
import threading
import time
import uuid

import volumes as VO

APP_DIR_NAME = "Характеристики Ozon"


def _data_root():
    if os.environ.get("OZON_CHARS_DATA"):
        return os.environ["OZON_CHARS_DATA"]
    if getattr(sys, "frozen", False) or sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, APP_DIR_NAME, "data")
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


DATA = _data_root()
_LOCK = threading.RLock()
_CUR = threading.local()          # магазин, выбранный в этом браузере (cookie)


def _read(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return copy.deepcopy(default)


def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# ------------------------------------------------------------------ магазины
def _profiles_path():
    return os.path.join(DATA, "profiles.json")


def _norm(p):
    p.setdefault("name", "Мой магазин")
    p.setdefault("client_id", "")
    p.setdefault("api_key", "")
    p.setdefault("demo", False)
    p.setdefault("ozon_data_db", "")   # путь к ozon.db «Статистики Ozon»; пусто — OZON_DATA_DB или /ozon_data/ozon.db
    p.setdefault("ozon_data_shop", "") # магазин в той базе; пусто — по Client-Id
    p["settings"] = VO.settings_of(p.get("settings"))
    p.setdefault("never", [])          # SKU / артикулы / ID товаров, которые программа никогда не меняет
    p.setdefault("menu_attrs", [])     # характеристики в меню «Характеристика» (названия, по порядку); пусто — все
    p.setdefault("cats", {})           # по категории: выбранная характеристика и ручные партии
    return p


def load_profiles():
    with _LOCK:
        d = _read(_profiles_path(), {"active": None, "profiles": []})
        if not d.get("profiles"):
            p = _norm({"id": uuid.uuid4().hex[:10]})
            d = {"active": p["id"], "profiles": [p]}
            _write(_profiles_path(), d)
        d["profiles"] = [_norm(p) for p in d["profiles"]]
        return d


def save_profiles(d):
    with _LOCK:
        _write(_profiles_path(), d)


def set_current(pid):
    _CUR.pid = pid


def current():
    return getattr(_CUR, "pid", None)


def get_profile(pid=None):
    d = load_profiles()
    pid = pid or current() or d.get("active")
    for p in d["profiles"]:
        if p["id"] == pid:
            return p
    return d["profiles"][0]


def save_profile(p):
    with _LOCK:
        d = load_profiles()
        for i, q in enumerate(d["profiles"]):
            if q["id"] == p["id"]:
                d["profiles"][i] = p
                break
        else:
            d["profiles"].append(p)
        save_profiles(d)


def update_profile(pid, fn):
    """Изменить магазин под замком: fn(profile)."""
    with _LOCK:
        p = get_profile(pid)
        fn(p)
        save_profile(p)
        return p


def unique_name(name, taken):
    """«Демо-магазин», «Демо-магазин 2»…: два магазина с одним названием в списке сверху не различить."""
    taken = {str(t or "").strip().lower() for t in taken}
    if name.strip().lower() not in taken:
        return name
    n = 2
    while f"{name} {n}".strip().lower() in taken:
        n += 1
    return f"{name} {n}"


def new_profile(name, demo=False):
    with _LOCK:
        d = load_profiles()
        # пустой магазин, созданный при первом запуске, убираем
        d["profiles"] = [q for q in d["profiles"] if q.get("api_key") or q.get("client_id") or q.get("demo")
                         or q.get("name") != "Мой магазин"]   # магазин, начатый пользователем, не теряется
        p = _norm({"id": uuid.uuid4().hex[:10], "name": unique_name(name, [q.get("name") for q in d["profiles"]]),
                   "demo": bool(demo)})
        d["profiles"].append(p)
        d["active"] = p["id"]
        save_profiles(d)
    set_current(p["id"])
    return p


def delete_profile(pid):
    with _LOCK:
        d = load_profiles()
        d["profiles"] = [p for p in d["profiles"] if p["id"] != pid]
        if d["active"] == pid:
            d["active"] = d["profiles"][0]["id"] if d["profiles"] else None
        save_profiles(d)


def set_active(pid):
    with _LOCK:
        d = load_profiles()
        if any(p["id"] == pid for p in d["profiles"]):
            d["active"] = pid
            save_profiles(d)
    set_current(pid)


# ------------------------------------------------------------------ файлы магазина
def shop_dir(pid, *rest):
    return os.path.join(DATA, "shops", pid, *rest)


def load(pid, name, default=None):
    return _read(shop_dir(pid, name), default)


def save(pid, name, obj):
    with _LOCK:
        _write(shop_dir(pid, name), obj)


# ------------------------------------------------------------------ журнал
def new_entry_id():
    return time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]


def save_entry(pid, e):
    save(pid, os.path.join("journal", e["id"] + ".json"), e)


def load_entry(pid, eid):
    if not eid or "/" in eid or "\\" in eid or ".." in eid:
        return None
    return load(pid, os.path.join("journal", eid + ".json"))


def list_entries(pid):
    d = shop_dir(pid, "journal")
    if not os.path.isdir(d):
        return []
    out = []
    for f in sorted(os.listdir(d), reverse=True):
        if f.endswith(".json"):
            e = _read(os.path.join(d, f), None)
            if e:
                out.append(e)
    return out
