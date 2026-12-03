#!/usr/bin/env python3
"""Ежедневно обновяване на регистъра на активните обществени поръчки.

Изтегля отворените данни на ЦАИС ЕОП (storage.eop.bg) за последните месеци,
оставя поръчките с неизтекъл срок за оферти, класифицира ги по дейностите
на всеки клиент (config/clients/*.json) и записва docs/data/<клиент>.json.

Без външни библиотеки: python3 scripts/update.py
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
CLIENTS_DIR = ROOT / "config" / "clients"
OUT_DIR = ROOT / "docs" / "data"
BASE = "https://storage.eop.bg/"
TZ = ZoneInfo("Europe/Sofia")
MONTHS_BACK = 6  # колко месеца назад да се търсят все още отворени поръчки
LINK = "https://app.eop.bg/today/{}"

OBLASTI = {
    "BG311": "Видин", "BG312": "Монтана", "BG313": "Враца", "BG314": "Плевен", "BG315": "Ловеч",
    "BG321": "Велико Търново", "BG322": "Габрово", "BG323": "Русе", "BG324": "Разград", "BG325": "Силистра",
    "BG331": "Варна", "BG332": "Добрич", "BG333": "Шумен", "BG334": "Търговище",
    "BG341": "Бургас", "BG342": "Сливен", "BG343": "Ямбол", "BG344": "Стара Загора",
    "BG411": "София (столица)", "BG412": "София (област)", "BG413": "Благоевград", "BG414": "Перник",
    "BG415": "Кюстендил", "BG421": "Пловдив", "BG422": "Хасково", "BG423": "Пазарджик",
    "BG424": "Смолян", "BG425": "Кърджали",
}
RAIONI = {
    "BG31": "Северозападен", "BG32": "Северен централен", "BG33": "Североизточен",
    "BG34": "Югоизточен", "BG41": "Югозападен", "BG42": "Южен централен",
}


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def file_url(kind: str, period: str, monthly: bool, folder: str) -> str:
    when = "през месец" if monthly else "на"
    name = f"Автоматично генерирани данни за {kind}, публикувани в ЦАИС ЕОП {when} {period}.json"
    return BASE + folder + "/" + urllib.parse.quote(name)


def fetch_json(url: str, tries: int = 3):
    """Връща списък със записи, None при 404 (файлът още не съществува)."""
    for attempt in range(1, tries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "registar-op/1.0"})
            with urllib.request.urlopen(req, timeout=120) as r:
                data = json.loads(r.read().decode("utf-8-sig"))
                return data if isinstance(data, list) else []
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                return None
            log(f"  HTTP {e.code} ({attempt}/{tries}) {url[-60:]}")
        except Exception as e:  # мрежова грешка, прекъсната връзка, лош JSON
            log(f"  {type(e).__name__}: {e} ({attempt}/{tries})")
        time.sleep(5 * attempt)
    raise RuntimeError(f"Неуспешно изтегляне: {urllib.parse.unquote(url)}")


def month_start(d: date, back: int) -> date:
    y, m = d.year, d.month - back
    while m <= 0:
        m += 12
        y -= 1
    return date(y, m, 1)


def load_notices(today: date) -> tuple[list[dict], list[str]]:
    """Месечните файлове за предходните месеци; за текущия (и за месец без
    готов месечен файл) — дневните файлове."""
    rows: list[dict] = []
    sources: list[str] = []
    for back in range(MONTHS_BACK, -1, -1):
        ms = month_start(today, back)
        tag = f"{ms:%m.%Y}"
        monthly = None
        if back > 0:
            monthly = fetch_json(file_url("поръчки", tag, True, f"open-data-{ms:%Y-%m}"))
        if monthly is not None:
            rows += monthly
            sources.append(f"{tag} ({len(monthly)})")
            log(f"месец {tag}: {len(monthly)}")
            continue
        last = today if back == 0 else (month_start(today, back - 1) - timedelta(days=1))
        n = 0
        d = ms
        while d <= last:
            daily = fetch_json(file_url("поръчки", f"{d:%d.%m.%Y}", False, f"open-data-{d:%Y-%m-%d}"))
            if daily:
                rows += daily
                n += len(daily)
            d += timedelta(days=1)
        sources.append(f"{tag} дневни ({n})")
        log(f"месец {tag} по дни: {n}")
    return rows, sources


def num(x) -> float | None:
    try:
        return float(str(x).replace(" ", "").replace(" ", "").replace(",", "."))
    except (TypeError, ValueError):
        return None


def parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s[:19]).replace(tzinfo=TZ)
    except ValueError:
        return None


def active(rows: list[dict], now: datetime) -> list[dict]:
    """Последното обявление за всяка поръчка/обособена позиция, с неизтекъл
    срок и непрекратено."""
    # Обособените позиции понякога нямат вид поръчка, процедура и др. —
    # наследяват ги от общия запис на поръчката.
    parents: dict[str, dict] = {}
    for r in rows:
        if r.get("isLot") != "Да":
            p = parents.get(r.get("uniqueProcurementNumber"))
            if p is None or (r.get("publicationDate") or "") >= (p.get("publicationDate") or ""):
                parents[r.get("uniqueProcurementNumber")] = r
    inherit = ("typeOfContract", "procedureType", "buyerName", "executionPlaceNuts",
               "isEuFunded", "europeanProgram", "subject", "isCancelled")
    for r in rows:
        if r.get("isLot") == "Да" and (p := parents.get(r.get("uniqueProcurementNumber"))):
            # ЦАИС ЕОП показва пълното досие само на страницата на цялата поръчка.
            r["_parentTenderId"] = p.get("tenderId")
            for f in inherit:
                if not r.get(f):
                    r[f] = p.get(f)
    latest: dict[str, dict] = {}
    for r in rows:
        key = f"{r.get('uniqueProcurementNumber')}|{r.get('lotIdentifier') or ''}"
        prev = latest.get(key)
        if prev is None or (r.get("publicationDate") or "") >= (prev.get("publicationDate") or ""):
            latest[key] = r
    out = []
    for r in latest.values():
        dl = parse_dt(r.get("submissionDeadline"))
        if dl is None or dl < now or r.get("isCancelled") == "Да":
            continue
        out.append(r)
    # Поръчка с обособени позиции: показваме позициите, не общия запис.
    with_lots = {r.get("uniqueProcurementNumber") for r in out if r.get("isLot") == "Да"}
    return [r for r in out if r.get("isLot") == "Да" or r.get("uniqueProcurementNumber") not in with_lots]


class Classifier:
    def __init__(self, cfg: dict):
        self.cats = [
            (c["id"], c["name"], tuple(c.get("cpv") or ()),
             re.compile(c["keywords"], re.I) if c.get("keywords") else None)
            for c in cfg["categories"]
        ]
        rules = cfg.get("keyword_only_rules", {})
        self.skip_types = set(rules.get("skip_contract_types", []))
        ex = rules.get("exclude")
        self.exclude = re.compile(ex, re.I) if ex else None

    def __call__(self, r: dict) -> tuple[str | None, list[dict]]:
        text = " ".join(filter(None, [r.get("subject"), r.get("lotTenderName")])).lower()
        cpv = str(r.get("mainCpvCode") or "")
        kw_ok = r.get("typeOfContract") not in self.skip_types and not (self.exclude and self.exclude.search(text))
        hits = []
        for cid, name, pre, rx in self.cats:
            if pre and cpv.startswith(pre):
                hits.append({"id": cid, "how": "cpv"})
            elif rx and kw_ok and rx.search(text):
                hits.append({"id": cid, "how": "kw"})
        if not hits:
            return None, []
        tier = "direct" if any(h["how"] == "cpv" for h in hits) else "partial"
        return tier, hits


def clean(s):
    return re.sub(r"\s+", " ", str(s or "")).strip()


def row_out(r: dict, tier: str, hits: list[dict], today: date) -> dict:
    nuts = r.get("executionPlaceNuts") or ""
    pub = (r.get("publicationDate") or "")[:10]
    dl = r.get("submissionDeadline") or ""
    if nuts in OBLASTI:
        oblast, raion = OBLASTI[nuts], RAIONI.get(nuts[:4], "")
    elif nuts[:4] in RAIONI:
        oblast, raion = "", RAIONI[nuts[:4]]
    elif nuts.startswith("BG"):
        oblast, raion = "", "Цялата страна"
    else:
        oblast, raion = "", "Извън България" if nuts else "Не е посочено"
    try:
        is_new = (today - date.fromisoformat(pub)).days <= 2
    except ValueError:
        is_new = False
    return {
        "id": f"{r.get('uniqueProcurementNumber')}|{r.get('lotIdentifier') or ''}",
        "unp": r.get("uniqueProcurementNumber"),
        "url": LINK.format(tid) if (tid := r.get("_parentTenderId") or r.get("tenderId")) else None,
        "subject": clean(r.get("subject")),
        "lot": clean(r.get("lotTenderName")) or None,
        "lotNo": r.get("lotIdentifier"),
        "buyer": clean(r.get("buyerName")),
        "nuts": nuts,
        "oblast": oblast,
        "raion": raion,
        "value": num(r.get("estimatedValue")),
        "currency": r.get("currency") or "EUR",
        "published": pub,
        "deadline": dl[:16],
        "procedure": clean(r.get("procedureType")),
        "type": clean(r.get("typeOfContract")),
        "cpv": r.get("mainCpvCode"),
        "cpvName": clean(r.get("mainCpvDescription")),
        "eu": r.get("isEuFunded") == "Да",
        "program": clean(r.get("europeanProgram")) or None,
        "tier": tier,
        "cats": hits,
        "new": is_new,
    }


def main():
    now = datetime.now(TZ)
    today = now.date()
    raw, sources = load_notices(today)
    if not raw:
        raise SystemExit("Няма изтеглени данни — регистърът не е променен.")
    act = active(raw, now)
    log(f"записи: {len(raw)}, активни: {len(act)}")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    index = {"updated": now.isoformat(timespec="minutes"), "sources": sources,
             "activeTotal": len(act), "clients": []}
    for path in sorted(CLIENTS_DIR.glob("*.json")):
        cfg = json.loads(path.read_text(encoding="utf-8"))
        classify = Classifier(cfg)
        excluded = {str(e).split()[0].strip() for e in cfg.get("excluded", []) if str(e).strip()}
        items = []
        skipped = 0
        for r in act:
            unp = r.get("uniqueProcurementNumber")
            if unp in excluded or f"{unp}|{r.get('lotIdentifier') or ''}" in excluded:
                skipped += 1
                continue
            tier, hits = classify(r)
            if tier:
                items.append(row_out(r, tier, hits, today))
        items.sort(key=lambda x: x["deadline"])
        out = {
            "client": {"id": cfg["id"], "name": cfg["name"], "website": cfg.get("website")},
            "categories": [{"id": c["id"], "name": c["name"]} for c in cfg["categories"]],
            "updated": index["updated"],
            "activeTotal": len(act),
            "items": items,
        }
        (OUT_DIR / f"{cfg['id']}.json").write_text(
            json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        index["clients"].append({"id": cfg["id"], "name": cfg["name"], "count": len(items)})
        log(f"{cfg['name']}: {len(items)} поръчки, изключени ръчно: {skipped}")
    (OUT_DIR / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
