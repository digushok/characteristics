"""Демо-Озон: магазин с картами памяти и флешками для проверки программы без настоящего кабинета.

Состояние (значения характеристик) хранится в файле магазина, поэтому изменения и откаты видны после перезапуска.
"""
import copy
import json
import os
import random
import re
import threading
import time
from datetime import datetime, timedelta, timezone

CARDS = (17028741, 93229, "Карта памяти", "Электроника")
FLASH = (17028742, 93230, "USB-флеш-накопитель", "Электроника")
A_VOL, A_BRAND, A_COLOR, A_SPEED, A_MODEL = 4383, 85, 10096, 6620, 9048

NUMS = [1, 2, 4, 8, 16, 20, 24, 28, 30, 31, 32, 33, 34, 36, 40, 48, 50, 60, 62, 63, 64, 65, 66, 70, 80, 96, 100,
        110, 120, 124, 125, 126, 127, 128, 129, 130, 132, 140, 150, 160, 200, 240, 250, 255, 256, 257, 260, 300,
        400, 480, 500, 510, 511, 512, 513, 520, 600, 750, 1000, 1020, 1023, 1024, 1025, 1030, 2000, 2040, 2047,
        2048, 2049]
UNITS = ["КБ", "МБ", "ГБ", "ТБ"]


def _dictionary():
    vals, i = [], 970000000
    for u in UNITS:
        for n in NUMS:
            i += 1
            vals.append({"id": i, "value": f"{n} {u}"})
    vals.append({"id": 970099999, "value": "Не указан"})
    return vals


DICT = _dictionary()
DICT_BY_ID = {v["id"]: v["value"] for v in DICT}
DICT_BY_VAL = {v["value"]: v["id"] for v in DICT}


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000000Z")


def _seed():
    rnd = random.Random(7)
    now = datetime.now(timezone.utc)
    prods, pid, n = [], 400000000, 0
    sizes7 = [(32, "ГБ"), (64, "ГБ"), (128, "ГБ"), (256, "ГБ"), (512, "ГБ"), (1, "ТБ"), (2, "ТБ")]
    # партии: сколько дней назад, сколько объёмов, текущие значения (как сейчас в магазине)
    # партии: сколько дней назад, сколько объёмов, текущие значения.
    # Состояние «пришла новая партия»: она и прошлая свежая обе с точным объёмом (повтор),
    # остальные расставлены по ступеням прошлым подбором — после «Автоматически» всё сдвинется на ступень.
    batches = [(2, 7, "exact"), (9, 6, "exact"), (17, 7, "МБ"), (26, 6, "ТБ"), (38, 7, "КБ"), (55, 6, "near")]
    brands = ["Kingmax", "Silicon", "Netac", "Apacer", "Transcend", "Smartbuy"]
    for bi, (days, cnt, state) in enumerate(batches):
        base = now - timedelta(days=days, hours=rnd.randint(0, 6))
        for si, (num, unit) in enumerate(sizes7[:cnt]):
            pid += 1
            n += 1
            created = base + timedelta(hours=rnd.randint(0, 20), minutes=rnd.randint(0, 59))
            name = f"Карта памяти microSDXC {brands[bi]} {num} {unit} UHS-I U3 V30 A2, 100 МБ/с, с адаптером"
            if state == "exact":
                cur = f"{num} {unit}"
            elif state == "near":
                cur = {32: "31 ГБ", 64: "63 ГБ", 128: "127 ГБ", 256: "255 ГБ", 512: "511 ГБ", 1: "1023 ГБ", 2: "2047 ГБ"}[num]
            else:
                alt = {"МБ": ["МБ", "ГБ"], "ТБ": ["ТБ", "МБ"], "КБ": ["КБ", "ТБ"]}[state]
                cur = f"{num} {alt[0] if unit != alt[0] else alt[1]}"
            prods.append(_prod(pid, f"MSD-{brands[bi][:3].upper()}-{num}{'T' if unit == 'ТБ' else 'G'}", name,
                               created, CARDS, cur, brands[bi], f"{brands[bi]} microSDXC Pro" if bi % 3 else ""))
    # товар без объёма в названии
    pid += 1
    prods.append(_prod(pid, "ADAPT-SD", "Адаптер microSD → SD", now - timedelta(days=70), CARDS, "Не указан", "Netac"))
    # флешки: одна партия
    for num in (16, 32, 64, 128, 256):
        pid += 1
        prods.append(_prod(pid, f"USB-{num}", f"USB-флешка Netac U351 {num} ГБ, USB 3.0, металл",
                           now - timedelta(days=12, hours=num % 7), FLASH, f"{num} ГБ", "Netac", "Netac U351"))
    return {"products": prods, "tasks": {}, "task_seq": 1000}


def _prod(pid, offer, name, created, cat, vol, brand, model=""):
    vid = DICT_BY_VAL.get(vol, 0)
    p = {
        "id": pid, "offer_id": offer, "name": name, "sku": str(pid + 1300000000),
        "description_category_id": cat[0], "type_id": cat[1], "created_at": _iso(created),
        "attributes": [
            {"id": A_VOL, "complex_id": 0, "values": [{"dictionary_value_id": vid, "value": vol}]},
            {"id": A_BRAND, "complex_id": 0, "values": [{"dictionary_value_id": 1, "value": brand}]},
            {"id": A_COLOR, "complex_id": 0, "values": [{"dictionary_value_id": 2, "value": "черный"}]},
        ],
    }
    if model:
        p["attributes"].append({"id": A_MODEL, "complex_id": 0, "values": [{"dictionary_value_id": 0, "value": model}]})
    return p


class MockOzon:
    def __init__(self, path=None):
        self.path = path
        self.lock = threading.Lock()
        self.state = None
        if path and os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    self.state = json.load(f)
            except Exception:
                self.state = None
        if not self.state:
            self.state = _seed()
            self._save()

    def _save(self):
        if not self.path:
            return
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.state, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    def handle(self, path, body):
        body = body or {}
        with self.lock:
            fn = getattr(self, "h_" + path.strip("/").replace("/", "_").replace("-", "_"), None)
            if not fn:
                return 404, {"code": 5, "message": f"демо-Озон не знает метод {path}"}
            return fn(body)

    # ---------------------------------------------------------------
    def h_v1_roles(self, b):
        return 200, {"roles": [
            {"name": "Product", "methods": ["/v4/product/info/attributes", "/v1/product/attributes/update",
                                            "/v5/product/info/prices", "/v1/product/import/prices"]},
            {"name": "Description Category", "methods": ["/v1/description-category/attribute",
                                                         "/v1/description-category/attribute/values"]},
            {"name": "Barcode", "methods": ["/v1/barcode/generate"]}],
            "expires_at": "2027-12-31T00:00:00Z"}

    def h_v4_product_info_attributes(self, b):
        f = b.get("filter") or {}
        items = self.state["products"]
        if f.get("product_id"):
            ids = {int(x) for x in f["product_id"]}
            items = [p for p in items if p["id"] in ids]
        if f.get("offer_id"):
            ids = set(f["offer_id"])
            items = [p for p in items if p["offer_id"] in ids]
        start = int(b.get("last_id") or 0)
        lim = int(b.get("limit") or 1000)
        page = items[start:start + lim]
        out = []
        for p in page:
            q = copy.deepcopy(p)
            q.pop("created_at", None)
            out.append(q)
        last = str(start + lim) if start + lim < len(items) else ""
        return 200, {"result": out, "last_id": last, "total": len(items)}

    def h_v3_product_info_list(self, b):
        ids = {int(x) for x in b.get("product_id") or []}
        offs = {str(x) for x in b.get("offer_id") or []}
        out = [{"id": p["id"], "offer_id": p["offer_id"], "name": p["name"], "created_at": p["created_at"],
                "sku": int(p["sku"]), "sources": [{"sku": int(p["sku"]), "source": "sds"}],
                "description_category_id": p["description_category_id"], "type_id": p["type_id"],
                "vat": "0.22", "currency_code": "RUB", "is_archived": bool(p.get("archived"))}
               for p in self.state["products"] if p["id"] in ids or p["offer_id"] in offs]
        return 200, {"items": out}

    def h_v1_description_category_tree(self, b):
        return 200, {"result": [{"description_category_id": 17027000, "category_name": "Электроника", "children": [
            {"description_category_id": CARDS[0], "category_name": "Карты памяти и флешки", "children": [
                {"type_id": CARDS[1], "type_name": CARDS[2], "children": []}]},
            {"description_category_id": FLASH[0], "category_name": "Флешки", "children": [
                {"type_id": FLASH[1], "type_name": FLASH[2], "children": []}]}]}]}

    def h_v1_description_category_attribute(self, b):
        return 200, {"result": [
            {"id": A_BRAND, "name": "Бренд", "dictionary_id": 28732849, "is_collection": False, "type": "String", "group_name": ""},
            {"id": A_VOL, "name": "Объем памяти", "dictionary_id": 1234, "is_collection": False, "type": "String", "group_name": "Технические"},
            {"id": A_MODEL, "name": "Название модели (для объединения в одну карточку)", "dictionary_id": 0, "is_collection": False, "type": "String", "group_name": ""},
            {"id": A_SPEED, "name": "Скорость чтения, Мб/с", "dictionary_id": 0, "is_collection": False, "type": "Decimal", "group_name": "Технические"},
            {"id": A_COLOR, "name": "Цвет товара", "dictionary_id": 1495, "is_collection": True, "type": "String", "group_name": ""}]}

    def h_v1_description_category_attribute_values(self, b):
        if int(b.get("attribute_id") or 0) != A_VOL:
            return 200, {"result": [], "has_next": False}
        last = int(b.get("last_value_id") or 0)
        lim = int(b.get("limit") or 2000)
        vals = [v for v in DICT if v["id"] > last][:lim]
        return 200, {"result": vals, "has_next": bool(vals) and vals[-1]["id"] < DICT[-1]["id"]}

    def h_v1_product_attributes_update(self, b):
        self.state["task_seq"] += 1
        tid = self.state["task_seq"]
        res = []
        byoffer = {p["offer_id"]: p for p in self.state["products"]}
        for it in b.get("items") or []:
            p = byoffer.get(it.get("offer_id"))
            if not p:
                res.append({"offer_id": it.get("offer_id"), "status": "failed",
                            "errors": [{"code": "NOT_FOUND", "message": "товар не найден"}]})
                continue
            err = None
            for a in it.get("attributes") or []:
                for v in a.get("values") or []:
                    did = int(v.get("dictionary_value_id") or 0)
                    if a["id"] == A_VOL and did and did not in DICT_BY_ID:
                        err = "значения нет в справочнике"
            if err:
                res.append({"offer_id": p["offer_id"], "product_id": p["id"], "status": "failed",
                            "errors": [{"code": "BAD_VALUE", "message": err}]})
                continue
            for a in it.get("attributes") or []:
                vals = [{"dictionary_value_id": int(v.get("dictionary_value_id") or 0),
                         "value": DICT_BY_ID.get(int(v.get("dictionary_value_id") or 0)) or v.get("value") or ""}
                        for v in a.get("values") or []]
                cur = next((x for x in p["attributes"] if x["id"] == a["id"]), None)
                if cur:
                    cur["values"] = vals
                else:
                    p["attributes"].append({"id": a["id"], "complex_id": 0, "values": vals})
            res.append({"offer_id": p["offer_id"], "product_id": p["id"], "status": "imported", "errors": []})
        self.state["tasks"][str(tid)] = {"items": res, "polls": 0}
        self._save()
        return 200, {"task_id": tid}

    def h_v3_product_import(self, b):
        """Создание карточек: новый товар с новым ID и SKU; артикул не должен повторяться."""
        self.state["task_seq"] += 1
        tid = self.state["task_seq"]
        byoffer = {p["offer_id"]: p for p in self.state["products"]}
        res = []
        for it in b.get("items") or []:
            off = str(it.get("offer_id") or "")
            if not off or off in byoffer:
                res.append({"offer_id": off, "product_id": 0, "status": "failed",
                            "errors": [{"code": "OFFER_ID_EXISTS", "message": "артикул уже используется"}]})
                continue
            if not it.get("price"):
                res.append({"offer_id": off, "product_id": 0, "status": "failed",
                            "errors": [{"code": "PRICE_REQUIRED", "message": "не указана цена"}]})
                continue
            new_id = max(p["id"] for p in self.state["products"]) + 1
            attrs = []
            for a in it.get("attributes") or []:
                attrs.append({"id": int(a["id"]), "complex_id": 0, "values": [
                    {"dictionary_value_id": int(v.get("dictionary_value_id") or 0),
                     "value": DICT_BY_ID.get(int(v.get("dictionary_value_id") or 0)) or v.get("value") or ""}
                    for v in a.get("values") or []]})
            p = {"id": new_id, "offer_id": off, "name": it.get("name") or "", "sku": str(new_id + 1300000000),
                 "description_category_id": int(it.get("description_category_id") or 0),
                 "type_id": int(it.get("type_id") or 0), "created_at": _iso(datetime.now(timezone.utc)),
                 "attributes": attrs, "images": it.get("images") or [], "barcode": "",
                 "price": {"price": float(it["price"]), "old_price": float(it.get("old_price") or 0),
                           "min_price": float(it.get("min_price") or 0), "net_price": 0.0}}
            self.state["products"].append(p)
            byoffer[off] = p
            res.append({"offer_id": off, "product_id": new_id, "status": "imported", "errors": []})
        self.state["tasks"][str(tid)] = {"items": res, "polls": 0}
        self.state.setdefault("imports", []).append(b.get("items") or [])
        self._save()
        return 200, {"result": {"task_id": tid}}

    def h_v1_barcode_generate(self, b):
        ids = {int(x) for x in b.get("product_ids") or []}
        for p in self.state["products"]:
            if p["id"] in ids and not p.get("barcode"):
                p["barcode"] = "OZN" + str(p["sku"])
        self._save()
        return 200, {"errors": []}

    def h_v1_product_archive(self, b):
        ids = {int(x) for x in b.get("product_id") or []}
        for p in self.state["products"]:
            if p["id"] in ids:
                p["archived"] = True
        self._save()
        return 200, {"result": True}

    def h_v1_product_update_offer_id(self, b):
        byoffer = {p["offer_id"]: p for p in self.state["products"]}
        errors = []
        for it in b.get("update_offer_id") or []:
            p, new = byoffer.get(it.get("offer_id")), str(it.get("new_offer_id") or "")
            if not p:
                errors.append({"offer_id": it.get("offer_id"), "message": "товар не найден"})
            elif not new or len(new) > 50:
                errors.append({"offer_id": p["offer_id"], "message": "неверный артикул"})
            elif new in byoffer and byoffer[new] is not p:
                errors.append({"offer_id": p["offer_id"], "message": "артикул уже используется"})
            else:
                byoffer.pop(p["offer_id"], None)
                p["offer_id"] = new
                byoffer[new] = p
        self._save()
        return 200, {"errors": errors}

    def _price(self, p):
        """Цены демо-товара: заданы при первом обращении (по объёму в названии), дальше — как записали."""
        if "price" not in p:
            m = re.search(r"(\d+)\s*(ГБ|ТБ)", p["name"])
            gb = (int(m.group(1)) * (1024 if m.group(2) == "ТБ" else 1)) if m else 8
            base = 290 + gb * 3 if gb < 1024 else 2990 + gb
            p["price"] = {"price": float(base), "old_price": float(round(base * 1.6, -1)), "min_price": 0.0,
                          "net_price": float(round(base * 0.45)) if p["id"] % 3 else 0.0}
        return p["price"]

    def h_v5_product_info_prices(self, b):
        f = b.get("filter") or {}
        items = self.state["products"]
        if f.get("product_id"):
            ids = {int(x) for x in f["product_id"]}
            items = [p for p in items if p["id"] in ids]
        out = [{"product_id": p["id"], "offer_id": p["offer_id"], "price": dict(self._price(p), currency_code="RUB")}
               for p in items[:int(b.get("limit") or 1000)]]
        self._save()
        return 200, {"items": out, "cursor": "", "total_items": len(out)}

    def h_v1_product_import_prices(self, b):
        byoffer = {p["offer_id"]: p for p in self.state["products"]}
        res = []
        for it in b.get("prices") or []:
            p = byoffer.get(it.get("offer_id"))
            if not p:
                res.append({"offer_id": it.get("offer_id"), "updated": False,
                            "errors": [{"code": "NOT_FOUND", "message": "товар не найден"}]})
                continue
            pr = self._price(p)
            new = dict(pr)
            for k in ("price", "old_price", "min_price", "net_price"):
                if k in it:
                    new[k] = float(it[k])
            if new["old_price"] and new["price"] >= new["old_price"]:
                res.append({"offer_id": p["offer_id"], "product_id": p["id"], "updated": False,
                            "errors": [{"code": "OLD_PRICE_LESS_THAN_PRICE", "message": "зачёркнутая цена должна быть больше цены"}]})
                continue
            p["price"] = new
            res.append({"offer_id": p["offer_id"], "product_id": p["id"], "updated": True, "errors": []})
        self._save()
        return 200, {"result": res}

    def h_v1_product_import_info(self, b):
        t = self.state["tasks"].get(str(b.get("task_id")))
        if not t:
            return 404, {"code": 5, "message": "задача не найдена"}
        t["polls"] += 1
        if t["polls"] == 1:
            items = [dict(x, status="pending", errors=[]) for x in t["items"]]
        else:
            items = t["items"]
        return 200, {"result": {"items": items, "total": len(items)}}
