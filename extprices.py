"""Цены из «Поставок» (вкладка «Цены» → «Применить»): проверить каждую цену, записать в Озон, прочитать обратно.

Запись — та же, что у пункта «Предельная цена» (engine.apply_changes): журнал, «Откатить», список «Не трогать».
Каждый товар сначала сверяется с Озоном: цена уже не та, от которой считали совет, — товар не меняется.
"""
import engine as E
import storage as ST
from ozon_api import OzonError

MAX_ITEMS = 100
CONFIRM_TRIES, CONFIRM_PAUSE = 3, 3.0         # Озон показывает новую цену не сразу


def now_prices(client, ids):
    """{product_id: {price — цена карточки, sale — с акциями продавца, old, min}} прямо из Озона."""
    out, cursor = {}, ""
    while True:
        body = {"filter": {"product_id": [str(x) for x in ids], "visibility": "ALL"}, "limit": 1000}
        if cursor:
            body["cursor"] = cursor
        js = client.post("/v5/product/info/prices", body)
        items = E._items(js)
        for it in items:
            pr = it.get("price") if isinstance(it.get("price"), dict) else it
            num = lambda k: float(E.price_text(pr.get(k)) or 0)  # noqa: E731
            out[int(it.get("product_id") or 0)] = {"price": num("price"), "old": num("old_price"), "min": num("min_price"),
                                                   "sale": num("marketing_seller_price") or num("price")}
        nxt = js.get("cursor") if isinstance(js, dict) else ""
        if not items or not nxt or nxt == cursor:
            return out
        cursor = nxt


def refuse(cur, was, new):
    """Почему эту цену ставить нельзя; можно — пусто. was — цена, от которой считали совет."""
    t = E.price_text
    if not cur or not cur["price"]:
        return "Озон не вернул цену товара"
    if was and abs(cur["sale"] - was) > 1:
        return f"в Озоне сейчас {t(cur['sale'])} ₽, а совет считался от {t(was)} ₽ — обновите данные"
    if new > cur["sale"] and cur["price"] - cur["sale"] > 1:
        return (f"товар продаётся по цене акции {t(cur['sale'])} ₽ (в карточке {t(cur['price'])} ₽) — цена карточки её не "
                "поднимет, меняйте в акции")
    if cur["old"] and new >= cur["old"]:
        return f"не ниже зачёркнутой цены {t(cur['old'])} ₽ — Озон не примет"
    if cur["min"] and new < cur["min"]:
        return f"ниже минимальной цены {t(cur['min'])} ₽, заданной в кабинете"
    return ""


def wanted(items):
    """Проверить запрос до любых обращений к Озону → {sku: (было, станет)}."""
    out = {}
    for it in items or []:
        sku, new, was = str(it.get("sku") or "").strip(), E.price_text(it.get("to")), E.price_text(it.get("from"))
        if not sku or not new or not was:
            raise OzonError("Для каждого товара нужны SKU, прежняя и новая цена")
        if sku in out:
            raise OzonError(f"Товар {sku} указан дважды")
        out[sku] = (float(was), float(new))
    if not out:
        raise OzonError("Нет цен для отправки")
    if len(out) > MAX_ITEMS:
        raise OzonError(f"Не больше {MAX_ITEMS} товаров за раз")
    return out


def apply(pid, items, progress):
    """items: [{sku, from, to}] → {items: [{sku, from, to, status: ok|failed|skipped|pending, error, now}], entries}."""
    want = wanted(items)
    find = lambda: {str(p.get("sku")): p for p in E.catalog(pid)["products"] if str(p.get("sku")) in want}  # noqa: E731
    by = find()
    if len(by) < len(want):                    # новая карточка — ещё не загружена сюда
        with E.part(progress, 0.0, 0.5):
            E.load_catalog(pid, progress)
        by = find()
    client = E.make_client(ST.get_profile(pid))
    E.tick(progress, "Сверяю цены с Озоном", 1, 4)
    cur = now_prices(client, [p["id"] for p in by.values()]) if by else {}
    res, groups = {}, {}
    for sku, (was, new) in want.items():
        p = by.get(sku)
        c = cur.get(p["id"]) if p else None
        err = refuse(c, was, new) if p else "такой карточки нет в магазине"
        res[sku] = {"sku": sku, "from": was, "to": new, "status": "failed" if err else "wait", "error": err,
                    "now": c["sale"] if c else None}
        if err:
            continue
        if abs(c["price"] - new) < .005:
            res[sku].update(status="ok" if abs(c["sale"] - new) <= 1 else "skipped", error="цена уже такая")
            continue
        groups.setdefault(E.cat_key(p), []).append((sku, p, new))
    # зачёркнутая цена в сохранённом списке могла устареть, а apply_changes проверяет по нему
    for field, k in (("price", "price"), ("old_price", "old")):
        E._patch_prices(pid, field, {i: c[k] for i, c in cur.items()})
    entries = []
    for key, part in groups.items():
        sku_of = {p["id"]: sku for sku, p, _n in part}
        before = {e["id"] for e in ST.list_entries(pid)}
        try:
            E.apply_changes(pid, key, E.PRICE_BY_ID[-1], [
                {"pid": p["id"], "values": [{"dictionary_value_id": 0, "value": E.price_text(new)}]} for _s, p, new in part],
                progress)
        except OzonError as e:                 # ответа нет или отказ на всё: что в Озоне — покажет сверка ниже
            for sku, _p, _n in part:
                res[sku].update(status="failed", error=str(e))
        for e in ST.list_entries(pid):
            if e["id"] in before or e.get("attr_id") != -1:
                continue
            entries.append(e["id"])
            for it in e["items"]:
                sku = sku_of.get(it["pid"])
                if sku and it["status"] != "wait":
                    res[sku].update(status=it["status"], error=it["error"])
    sent = {p["id"]: sku for part in groups.values() for sku, p, _n in part if res[sku]["status"] != "skipped"}
    try:
        for n in range(CONFIRM_TRIES if sent else 0):
            client.sleep(CONFIRM_PAUSE * client.speed)
            E.tick(progress, "Проверяю, что цена применилась", 3, 4)
            for i, c in now_prices(client, list(sent)).items():
                r = res.get(sent.get(i))
                if r:
                    r["now"], r["seen"] = c["sale"], abs(c["price"] - r["to"]) < .005
            if all(res[s].get("seen") for s in sent.values() if res[s]["status"] == "ok"):
                break
    except OzonError as e:
        E.tick(progress, f"Проверить не удалось: {e}")
    for sku in sent.values():
        r = res[sku]
        if r.pop("seen", False):
            r.update(status="ok", error="" if abs(r["now"] - r["to"]) <= 1 else
                     f"цена карточки изменена, но продаётся по {E.price_text(r['now'])} ₽ — действует акция")
        elif r["status"] == "ok":
            r.update(status="pending", error="Озон принял цену, но пока показывает прежнюю — проверьте через несколько минут")
    ok = sum(1 for r in res.values() if r["status"] == "ok")
    E.tick(progress, f"Готово: цена изменена у {ok} из {len(res)}", 4, 4)
    return {"items": list(res.values()), "entries": entries, "ok": ok, "total": len(res)}
