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
from datetime import datetime, timedelta
from statistics import median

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


def _msk(ts):
    """Время базы (UTC, «2026-12-24T05:10:00Z») → «24.12 08:10» по Москве; непонятное — пусто."""
    try:
        t = datetime.fromisoformat(str(ts or "")[:19].replace(" ", "T")) + timedelta(hours=3)
    except ValueError:
        return ""
    return t.strftime("%d.%m %H:%M")


def stocks(path, shop):
    """Остатки FBO магазина на складах Озона — как stock_now в «Поставках» («Цены»): «доступно к продаже» последнего
    снимка (snap_stock_cluster) минус заказы после него. В снимке товара нет: 0, если и по карточке 0 (распродан,
    в архиве), иначе неизвестно — такого SKU в ответе нет.
    → ({sku: {q, way — едет на склады, sold — вычтено заказов, at, cl: [[кластер, шт]]}}, {product_id: sku}, время снимка)."""
    c = connect(path)
    try:
        last = (c.execute("SELECT MAX(date_msk) FROM snap_stock_cluster WHERE shop=?", (shop,)).fetchone()[0]
                if _has_table(c, "snap_stock_cluster") else None)
        if not last:
            raise StatError("«Статистика Ozon» ещё не собрала остатки")
        out, raw = {}, {}
        for sku, name, at, a, w in c.execute(
                "SELECT sku, cluster_name, MAX(snapshot_at), SUM(COALESCE(available, 0)), SUM(COALESCE(transit, 0) + "
                "COALESCE(requested, 0) + COALESCE(replenishment, 0)) FROM snap_stock_cluster "
                "WHERE shop=? AND date_msk=? GROUP BY sku, cluster_name", (shop, last)):
            s = str(sku)
            x = out.setdefault(s, {"q": 0, "way": 0, "sold": 0, "at": "", "cl": []})
            x["q"] += int(a or 0)
            x["way"] += int(w or 0)
            raw[s] = max(raw.get(s, ""), str(at or ""))
            if a:
                x["cl"].append([name or "склад не указан", int(a)])
        oldest = min((t for t in raw.values() if t), default="")
        if oldest and _has_table(c, "hist_posting_item"):
            # сутки запаса: день заказа — по Москве, время снимка — UTC
            since = (datetime.fromisoformat(oldest[:10]) - timedelta(days=1)).strftime("%Y-%m-%d")
            for sku, ts, n in c.execute(
                    "SELECT sku, created_at, quantity FROM hist_posting_item WHERE shop=? AND scheme='FBO' "
                    "AND date_msk>=? AND COALESCE(status, '')<>'cancelled'", (shop, since)):
                s = str(sku)
                if raw.get(s) and str(ts or "")[:19] >= raw[s][:19]:
                    take = min(out[s]["q"], int(n or 0))
                    out[s]["q"] -= take
                    out[s]["sold"] += take
        for s, x in out.items():
            x["at"] = _msk(raw[s])
            x["cl"].sort(key=lambda y: (-y[1], y[0]))
        by_pid = {}
        cols = _columns(c, "dim_product")
        if {"product_id", "sku"} <= cols:
            for pid, sku, n in c.execute(
                    f"SELECT product_id, sku, {'stock_fbo' if 'stock_fbo' in cols else 'NULL'} FROM dim_product "
                    "WHERE shop=? AND sku IS NOT NULL", (shop,)):
                by_pid[str(pid)] = str(sku)
                if n == 0 and str(sku) not in out:
                    out[str(sku)] = {"q": 0, "way": 0, "sold": 0, "at": "", "cl": []}
        return out, by_pid, _msk(max(raw.values(), default=""))
    except sqlite3.Error as e:
        raise StatError(f"остатки в базе «Статистики Ozon» не читаются: {e}")
    finally:
        c.close()


def product_stocks(profile, prods):
    """Остатки товаров [{id, sku}]: ({product_id: остаток}, {"state": ok|error, "at", "note"}). Неизвестный — без записи."""
    try:
        path = db_path(profile)
        st, by_pid, at = stocks(path, pick_shop(path, profile)[0])
    except StatError as e:
        return {}, {"state": "error", "at": "", "note": str(e)}
    out = {}
    for p in prods:
        x = st.get(str(p.get("sku") or "")) or st.get(by_pid.get(str(p["id"]), ""))
        if x:
            out[p["id"]] = x
    return out, {"state": "ok", "at": at, "note": ""}


def sales(path, shop):
    """Продажи по FBO за всё время, что их собрала «Статистика Ozon» (hist_posting_item), без отмен.
    → ({sku: {q — продано штук, last — день последнего заказа по Москве}}, {product_id: sku}, известные SKU,
    первый день заказов)."""
    c = connect(path)
    try:
        since = (c.execute("SELECT MIN(date_msk) FROM hist_posting_item WHERE shop=? AND scheme='FBO'", (shop,)).fetchone()[0]
                 if _has_table(c, "hist_posting_item") else None)
        if not since:
            raise StatError("«Статистика Ozon» ещё не собрала заказы FBO")
        out = {str(sku): {"q": int(n or 0), "last": str(last or "")[:10]} for sku, n, last in c.execute(
            "SELECT sku, SUM(quantity), MAX(date_msk) FROM hist_posting_item WHERE shop=? AND scheme='FBO' "
            "AND COALESCE(status, '')<>'cancelled' GROUP BY sku", (shop,))}
        by_pid, known = {}, set(out)
        if _has_table(c, "dim_product") and {"product_id", "sku"} <= _columns(c, "dim_product"):
            for pid, sku in c.execute("SELECT product_id, sku FROM dim_product WHERE shop=? AND sku IS NOT NULL", (shop,)):
                by_pid[str(pid)] = str(sku)
                known.add(str(sku))
        return out, by_pid, known, str(since)[:10]
    except sqlite3.Error as e:
        raise StatError(f"заказы в базе «Статистики Ozon» не читаются: {e}")
    finally:
        c.close()


def product_sales(profile, prods):
    """Продажи FBO товаров [{id, sku}]: ({product_id: {q, last}}, {"state": ok|error, "since", "note"}).
    q = 0 — «Статистика» товар знает, а заказов не было; товара в ней нет — без записи."""
    try:
        path = db_path(profile)
        got, by_pid, known, since = sales(path, pick_shop(path, profile)[0])
    except StatError as e:
        return {}, {"state": "error", "since": "", "note": str(e)}
    out = {}
    for p in prods:
        skus = {str(p.get("sku") or ""), by_pid.get(str(p["id"]), "")} - {""}
        hit = [got[s] for s in skus if s in got]
        if hit:
            out[p["id"]] = {"q": sum(x["q"] for x in hit), "last": max(x["last"] for x in hit)}
        elif skus & known:
            out[p["id"]] = {"q": 0, "last": ""}
    return out, {"state": "ok", "since": since, "note": ""}


# цена покупателя: по последним заказам с той же ценой продавца, что у самого свежего
BUYER_ORDERS = 10           # не больше стольких заказов
BUYER_HOURS = 24            # и не раньше, чем за столько часов до самого свежего
BUYER_NEAR = 3              # заказов Москва→Москва и СПб→СПб, начиная с которых берём только их
FOREIGN = ("беларус", "казахстан", "алмат", "астан", "армени", "узбек", "ташкент", "ереван", "минск")


def buyer_prices(path, shop):
    """Сколько платит покупатель: медиана «Оплачено покупателем» по последним заказам FBO без отмен и заказов за 1 ₽.
    Берутся только заказы с той ценой продавца, что у самого свежего (после смены цены старые не мешают);
    заграница не в счёт, а если есть хотя бы 3 заказа Москва→Москва или СПб→СПб — только они.
    → ({sku: {p — ₽, seller — цена продавца, n — заказов, near — из них по Москве и СПб, at}}, {product_id: sku})."""
    c = connect(path)
    try:
        if not (_has_table(c, "hist_posting_item")
                and {"customer_price", "price", "created_at", "posting_number"} <= _columns(c, "hist_posting_item")):
            raise StatError("в базе «Статистики Ozon» нет цен покупателя — обновите её")
        last = c.execute("SELECT MAX(date_msk) FROM hist_posting_item WHERE shop=? AND customer_price>0", (shop,)).fetchone()[0]
        if not last:
            return {}, {}
        since = (datetime.fromisoformat(last[:10]) - timedelta(days=30)).strftime("%Y-%m-%d")
        post = _has_table(c, "hist_posting") and {"posting_number", "status", "cluster_from", "cluster_to"} <= _columns(c, "hist_posting")
        join = ("LEFT JOIN hist_posting p ON p.shop=i.shop AND p.posting_number=i.posting_number" if post else "")
        cols = "COALESCE(p.cluster_from, ''), COALESCE(p.cluster_to, ''), COALESCE(p.status, '')" if post else "'', '', ''"
        per = {}
        for sku, ts, price, paid, st, fr, to, pst in c.execute(
                f"SELECT i.sku, i.created_at, i.price, i.customer_price, COALESCE(i.status, ''), {cols} "
                f"FROM hist_posting_item i {join} WHERE i.shop=? AND i.scheme='FBO' AND i.date_msk>=? "
                "AND i.customer_price>1.5 AND i.price>1.5", (shop, since)):
            fr, to = fr.lower(), to.lower()
            if "cancelled" in (st, pst) or any(x in to for x in FOREIGN):
                continue
            try:
                t = datetime.fromisoformat(str(ts)[:19].replace(" ", "T"))
            except ValueError:
                continue
            near = fr == to and ("москва" in to or "санкт" in to)
            per.setdefault(str(sku), []).append((t, float(price), float(paid), near))
        out = {}
        for sku, rows in per.items():
            rows.sort(reverse=True)
            newest, seller = rows[0][0], rows[0][1]
            same = [r for r in rows if r[1] == seller and newest - r[0] <= timedelta(hours=BUYER_HOURS)]
            near = [r for r in same if r[3]]
            use = (near if len(near) >= BUYER_NEAR else same)[:BUYER_ORDERS]
            out[sku] = {"p": round(median(r[2] for r in use)), "seller": round(seller), "n": len(use),
                        "near": sum(1 for r in use if r[3]), "at": _msk(newest.isoformat())}
        by_pid = {}
        if _has_table(c, "dim_product") and {"product_id", "sku"} <= _columns(c, "dim_product"):
            by_pid = {str(pid): str(sku) for pid, sku in c.execute(
                "SELECT product_id, sku FROM dim_product WHERE shop=? AND sku IS NOT NULL", (shop,))}
        return out, by_pid
    except sqlite3.Error as e:
        raise StatError(f"цены покупателя в базе «Статистики Ozon» не читаются: {e}")
    finally:
        c.close()


def product_buyer_prices(profile, prods):
    """Цена покупателя товаров [{id, sku}]: ({product_id: цена}, {"state": ok|error, "note"}). Не было заказов — без записи."""
    try:
        path = db_path(profile)
        got, by_pid = buyer_prices(path, pick_shop(path, profile)[0])
    except StatError as e:
        return {}, {"state": "error", "note": str(e)}
    out = {}
    for p in prods:
        x = got.get(str(p.get("sku") or "")) or got.get(by_pid.get(str(p["id"]), ""))
        if x:
            out[p["id"]] = x
    return out, {"state": "ok", "note": ""}
