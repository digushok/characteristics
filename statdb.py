"""Партии из базы программы «Статистика Ozon» (digushok/ozon_data, файл ozon.db). Только чтение.

Партия = группа SKU «Статистики» (таблица sku_groups: одна группа — одна партия, карточки одного типа,
созданные в один день или на день позже; там же их правят вручную). Так же читают базу «Поставки».
Товар ищется по SKU, иначе по ID товара (dim_product). Карточки, которых в базе ещё нет (созданы после
последнего сбора), остаются «Без партии» и не меняются, пока «Статистика» их не соберёт.
Демо-магазин базы не читает — делит по дате создания (volumes.make_batches).

Где база: путь из «Настроек» магазина, иначе переменная OZON_DATA_DB, иначе /ozon_data/ozon.db
(на сервере папка данных «Статистики» подключена к контейнеру, server/compose.yml).
"""
import json
import os
import sqlite3
import urllib.request

DEFAULT_DB = "/ozon_data/ozon.db"


class StatError(Exception):
    pass


def db_path(profile=None):
    return ((profile or {}).get("ozon_data_db") or os.environ.get("OZON_DATA_DB") or DEFAULT_DB).strip()


def connect(path):
    if not path or not os.path.isfile(path):
        raise StatError(f"Нет базы «Статистики Ozon»: {path or 'путь не указан'}")
    uri = "file:" + urllib.request.pathname2url(os.path.abspath(path)) + "?mode=ro"
    try:
        return sqlite3.connect(uri, uri=True, timeout=15)
    except sqlite3.Error as e:
        raise StatError(f"База «Статистики Ozon» не открывается: {e}")


def _has_table(c, name):
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def _columns(c, table):
    return {r[1] for r in c.execute(f"PRAGMA table_info({table})")}


def shops_of(path):
    """Магазины базы: [{code, name, client_id}]. Имена и Client-Id — из shops.json рядом с базой и dim_shop."""
    info = {}
    try:
        with open(os.path.join(os.path.dirname(path), "shops.json"), encoding="utf-8") as f:
            for s in json.load(f).get("shops") or []:
                if s.get("code"):
                    info[s["code"]] = {"name": s.get("name") or s["code"], "client_id": str(s.get("client_id") or "")}
    except (OSError, ValueError, AttributeError):
        pass
    c = connect(path)
    try:
        if not _has_table(c, "sku_groups"):
            raise StatError("В базе «Статистики Ozon» нет групп SKU — обновите «Статистику Ozon»")
        codes = {r[0] for r in c.execute("SELECT DISTINCT shop FROM sku_groups") if r[0]}
        if _has_table(c, "dim_shop"):
            for code, name in c.execute("SELECT shop, name FROM dim_shop"):
                if code in codes or code in info:
                    codes.add(code)
                    info.setdefault(code, {"name": name or code, "client_id": ""})
    except sqlite3.Error as e:
        raise StatError(f"База «Статистики Ozon» не читается: {e}")
    finally:
        c.close()
    return [dict(code=x, **info.get(x, {"name": x, "client_id": ""})) for x in sorted(codes | set(info))]


def pick_shop(path, profile):
    """Магазин базы для магазина этой программы: выбранный в «Настройках», иначе по Client-Id, иначе единственный."""
    want = (profile or {}).get("ozon_data_shop")
    shops = shops_of(path)
    if want and any(s["code"] == want for s in shops):
        return want, shops
    cid = str((profile or {}).get("client_id") or "").strip()
    hit = [s for s in shops if cid and s.get("client_id") == cid]
    if hit:
        return hit[0]["code"], shops
    if len(shops) == 1:
        return shops[0]["code"], shops
    raise StatError("Не понятно, какой магазин «Статистики Ozon» брать — выберите его в «Настройках»")


def groups(path, shop):
    """Группы SKU магазина: {"by_sku": {sku: ключ}, "by_pid": {product_id: ключ}, "names": {ключ: имя}}."""
    c = connect(path)
    try:
        has_name = "group_name" in _columns(c, "sku_groups")
        rows = c.execute(
            f"SELECT sku, group_key, {'group_name' if has_name else 'NULL'} FROM sku_groups "
            "WHERE shop = ? AND group_key IS NOT NULL AND group_key <> ''", (shop,)).fetchall()
        by_pid = {}
        if _has_table(c, "dim_product") and {"product_id", "sku"} <= _columns(c, "dim_product"):
            for pid, key in c.execute(
                    "SELECT p.product_id, g.group_key FROM dim_product p JOIN sku_groups g "
                    "ON g.shop = p.shop AND g.sku = p.sku WHERE p.shop = ? AND g.group_key IS NOT NULL", (shop,)):
                if pid:
                    by_pid[str(pid)] = key
    except sqlite3.Error as e:
        raise StatError(f"База «Статистики Ozon» не читается: {e}")
    finally:
        c.close()
    by_sku, names = {}, {}
    for sku, key, name in rows:
        by_sku[str(sku)] = key
        names[key] = name or names.get(key) or key
    return {"by_sku": by_sku, "by_pid": by_pid, "names": names}


def load(profile):
    """Группы для магазина: (groups или None, сведения для экрана {path, shop, shop_name, error})."""
    info = {"path": db_path(profile), "shop": "", "shop_name": "", "error": ""}
    try:
        shop, shops = pick_shop(info["path"], profile)
        info["shop"] = shop
        info["shop_name"] = next((s["name"] for s in shops if s["code"] == shop), shop)
        return groups(info["path"], shop), info
    except StatError as e:
        info["error"] = str(e)
        return None, info


def key_of(g, p):
    """Ключ группы товара p ({id, sku}) или None — в базе его нет."""
    if not g:
        return None
    return g["by_sku"].get(str(p.get("sku") or "")) or g["by_pid"].get(str(p.get("id") or ""))


def reviews(path, shop):
    """Оценки покупателей по SKU из «Статистики Ozon» (таблица hist_review): {sku: (сумма оценок, их число)}
    или None — отзывы не собираются (нет подписки «Управление отзывами» / Premium Pro). В расчёт — только отзывы,
    которые участвуют в рейтинге товара (is_rating_participant; неизвестно — участвует), как product_rating витрины."""
    c = connect(path)
    try:
        if not _has_table(c, "hist_review"):
            return None
        collected = c.execute("SELECT 1 FROM hist_review WHERE shop=? LIMIT 1", (shop,)).fetchone()
        if not collected and _has_table(c, "run_methods"):
            collected = c.execute("SELECT 1 FROM run_methods WHERE shop=? AND collector='reviews' AND status='ok' "
                                  "LIMIT 1", (shop,)).fetchone()
        if not collected:
            return None
        part = "COALESCE(is_rating_participant, 1)=1" if "is_rating_participant" in _columns(c, "hist_review") else "1"
        out = {}
        for sku, s, k in c.execute(
                f"SELECT sku, SUM(rating), COUNT(*) FROM hist_review WHERE shop=? AND sku IS NOT NULL "
                f"AND rating BETWEEN 1 AND 5 AND {part} GROUP BY sku", (shop,)):
            out[str(sku)] = (float(s or 0), int(k or 0))
        return out
    except sqlite3.Error as e:
        raise StatError(f"Отзывы в базе «Статистики Ozon» не читаются: {e}")
    finally:
        c.close()


def model_ratings(profile, sku_models):
    """Рейтинг модели = среднее арифметическое рейтингов всех её SKU (договорённость с пользователем, 1.7.1):
    рейтинг SKU — средняя его оценок, SKU без отзывов не учитываются. sku_models: {ключ модели: [SKU]}.
    → ({ключ: {"r": 4.83, "n": отзывов всего, "k": SKU с отзывами, "m": SKU в модели}}, {"state": ok|none|error, "note": ...})."""
    try:
        shop, _ = pick_shop(db_path(profile), profile)
        rv = reviews(db_path(profile), shop)
    except StatError as e:
        return {}, {"state": "error", "note": f"рейтинг неизвестен: {e}"}
    if rv is None:
        return {}, {"state": "none", "note": "рейтинг неизвестен: «Статистика Ozon» не собирает отзывы "
                                             "(нужна подписка «Управление отзывами» или Premium Pro)"}
    out = {}
    for k, skus in sku_models.items():
        rs, n = [], 0
        for sku in set(map(str, skus)):
            s, c = rv.get(sku, (0.0, 0))
            if c:
                rs.append(s / c)
                n += c
        out[k] = {"r": round(sum(rs) / len(rs), 2) if rs else None, "n": n, "k": len(rs), "m": len(set(skus))}
    return out, {"state": "ok", "note": "рейтинг модели — среднее рейтингов всех её SKU, по отзывам из «Статистики Ozon»"}
