#!/usr/bin/env python3
"""OSRS-hintahälytys.

Hakee GE-hinnat OSRS Wikin ilmaisesta hinta-API:sta ja lähettää ilmoituksen
puhelimeesi ntfy-sovellukseen (tai Discordiin), kun hinta alittaa tai ylittää
rajan, jonka olet asettanut tiedostoon alerts.json.

Käyttö:
  python3 halytys.py                  tarkistaa rajat kerran (GitHub ajaa tätä)
  python3 halytys.py --tila tilanne   lähettää salkun tilanteen
  python3 halytys.py --tila testi     testaa ilmoitukset ja esineiden nimet
  python3 halytys.py --silmukka 300   tarkistaa 5 min välein omalla koneella
  python3 halytys.py --kuiva          tulostaa viestit lähettämättä niitä

Ympäristömuuttujat:
  NTFY_TOPIC       ntfy-aiheesi nimi (pidä salassa, toimii kuin salasana)
  NTFY_SERVER      ntfy-palvelin, oletus https://ntfy.sh
  DISCORD_WEBHOOK  vapaaehtoinen Discord-webhookin osoite
  WIKI_UA_CONTACT  vapaaehtoinen yhteystieto (esim. Discord-nimi), jonka
                   Wiki toivoo User-Agentiin

Käyttää vain Pythonin vakiokirjastoa, eli mitään ei tarvitse asentaa.
"""

import argparse
import datetime
import difflib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = os.environ.get("WIKI_API", "https://prices.runescape.wiki/api/v1/osrs").rstrip("/")
CHART = "https://prices.runescape.wiki/osrs/item/{}"
TAX_RATE = 0.02      # GE-vero 2 %
TAX_CAP = 5_000_000  # vero enintään 5m per esine
REARM = 0.02         # uusi hälytys samasta rajasta vasta, kun hinta on käynyt 2 % rajan toisella puolella
NEAR = 0.05          # tilanneviesti merkitsee rajat, joihin on alle 5 %
OLD_HOURS = 6        # varoitus, jos viimeisin kauppa on tätä vanhempi
FAIL_WARN = 8        # varoitus, jos hinnat eivät tule näin monta kertaa peräkkäin
RECHECK = 86400      # tuntematon nimi tarkistetaan uudelleen kerran vuorokaudessa
SPIKE_PCT = 5.0      # piikki = hinta käy näin monta % yli vuorokauden mediaanin (esinekohtaisesti "piikki")
SPIKE_HOURS = 10     # piikkejä etsitään näin monen tunnin ajalta (GitHub ajaa tarkistuksen harvakseltaan)
SPIKE_COOLDOWN = 6 * 3600  # saman esineen uusi piikkihälytys vasta 6 h päästä, ellei piikki kasva 2 %
HERE = Path(__file__).resolve().parent


class ConfigError(Exception):
    pass


# ---------- luvut ----------

def parse_gp(value):
    """'156m', '10.5m', '10,5m', '1.3b', '100k', '10,368' tai 1393500002 -> kokonaisluku."""
    if isinstance(value, bool):
        raise ValueError(f"'{value}' ei ole hinta")
    if isinstance(value, (int, float)):
        return int(round(value))
    s = str(value).strip().lower().replace("gp", "")
    for ch in (" ", "_", "\u00a0", "\u202f"):
        s = s.replace(ch, "")
    mult = 1
    if s[-1:] in ("k", "m", "b"):
        mult = {"k": 10**3, "m": 10**6, "b": 10**9}[s[-1]]
        s = s[:-1].replace(",", ".")
    else:
        s = s.replace(",", "")
        _, dot, tail = s.partition(".")
        if s.count(".") > 1 or (dot and len(tail) == 3):
            s = s.replace(".", "")  # piste tuhaterottimena: 10.368 = 10368
    try:
        return int(round(float(s) * mult))
    except ValueError:
        raise ValueError(f"'{value}' ei ole hinta") from None


def parse_threshold(raw, direction, osto):
    """'156m' -> 156000000. '-15%' -> 15 % ostohinnan alle.
    Ilman etumerkkiä prosentti tarkoittaa alle-rajassa miinusta ja yli-rajassa plussaa."""
    if isinstance(raw, str) and raw.strip().endswith("%"):
        if not osto:
            raise ValueError(f"raja {raw} tarvitsee ostohinnan (osto)")
        s = raw.strip()[:-1].replace("\u2212", "-").replace(",", ".").replace(" ", "")
        try:
            pct = float(s)
        except ValueError:
            raise ValueError(f"'{raw}' ei ole prosentti") from None
        if s[:1] not in ("+", "-") and direction == "alle":
            pct = -pct
        return int(round(osto * (1 + pct / 100)))
    return parse_gp(raw)


def gp(n, sig=4):
    """1388074494 -> 1.388b, 156400000 -> 156.4m, 302335 -> 302.3k (sig = merkitsevät numerot)"""
    a = abs(n)
    sign = "-" if n < 0 else ""
    for div, suf in ((10**9, "b"), (10**6, "m"), (10**3, "k")):
        if a >= div:
            v = a / div
            dec = max(0, sig - (1 if v < 10 else 2 if v < 100 else 3))
            return sign + f"{v:.{dec}f}".rstrip("0").rstrip(".") + suf
    return sign + str(int(round(a)))


def sgp(n):
    """Voitto etumerkillä ja kolmella merkitsevällä numerolla: +1.51m, -37m"""
    return ("+" if n >= 0 else "") + gp(n, sig=3)


def tax_each(price, exempt=False):
    return 0 if exempt else min(int(price * TAX_RATE), TAX_CAP)


def pnl(item, price):
    """Voitto verojen jälkeen (gp, %), jos osto ja kpl on annettu."""
    if not item["osto"] or not item["kpl"]:
        return None
    cost = item["osto"] * item["kpl"]
    net = (price - tax_each(price, item["verovapaa"])) * item["kpl"]
    return net - cost, (net - cost) / cost * 100


def norm(name):
    return " ".join(str(name).replace("\u2019", "'").lower().split())


# ---------- asetukset ja tila ----------

def load_config(path):
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise ConfigError(f"asetustiedostoa ei löydy: {path}") from None
    try:
        cfg = json.loads(text)
    except json.JSONDecodeError as e:
        raise ConfigError(f"alerts.json on rikki rivillä {e.lineno}, kohdassa {e.colno} ({e.msg}). "
                          "Tarkista pilkut ja lainausmerkit.") from None
    entries = cfg.get("esineet") if isinstance(cfg, dict) else cfg
    if not isinstance(entries, list) or not entries:
        raise ConfigError('alerts.json: lista "esineet" puuttuu tai on tyhjä.')
    items = []
    for n, e in enumerate(entries, 1):
        if not isinstance(e, dict) or not str(e.get("esine", "")).strip():
            raise ConfigError(f'alerts.json: {n}. kohdasta puuttuu "esine".')
        name = str(e["esine"]).strip()
        try:
            osto = parse_gp(e["osto"]) if e.get("osto") not in (None, "") else None
            kpl = parse_gp(e["kpl"]) if e.get("kpl") not in (None, "") else (1 if osto else 0)
            rules = []
            for direction in ("alle", "yli"):
                raws = e.get(direction)
                if raws in (None, "", []):
                    continue
                for raw in raws if isinstance(raws, list) else [raws]:
                    rules.append((direction, parse_threshold(raw, direction, osto), str(raw).strip()))
            item_id = int(e["id"]) if e.get("id") not in (None, "") else None
            spike = e.get("piikki", SPIKE_PCT)
            if spike is False or str(spike).strip().lower() in ("", "ei", "none", "false"):
                spike = None
            else:
                spike = float(str(spike).replace("%", "").replace(",", ".").strip())
        except (ValueError, TypeError) as ex:
            raise ConfigError(f"alerts.json, {name}: {ex}. Käytä esim. 156m, 10.5m, 283 tai -15%.") from None
        items.append({"name": name, "id": item_id, "osto": osto, "kpl": kpl,
                      "verovapaa": bool(e.get("verovapaa")), "rules": rules,
                      "huom": str(e.get("huom", "")).strip(), "piikki": spike})
    return items


def load_state(path):
    try:
        state = json.loads(Path(path).read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def save_state(path, state):
    Path(path).write_text(json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                          encoding="utf-8")


# ---------- verkko ----------

def user_agent():
    contact = os.environ.get("WIKI_UA_CONTACT", "").strip()
    return "osrs-hintahalytys/1.0 (oma hintahalytys" + (f"; {contact}" if contact else "") + ")"


def http_json(url, payload=None, tries=3):
    headers = {"User-Agent": user_agent(), "Accept": "application/json"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    parts = urllib.parse.urlsplit(url)
    where = parts.netloc if "discord" in parts.netloc else parts.netloc + parts.path
    err = "?"
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
            return json.loads(raw) if raw.strip() else None
        except urllib.error.HTTPError as e:
            err = f"HTTP {e.code}"
            if 400 <= e.code < 500 and e.code != 429:
                break
        except (urllib.error.URLError, OSError, ValueError) as e:
            err = str(getattr(e, "reason", e))
        if attempt < tries - 1:
            time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"{where}: {err}")


def make_sender(dry):
    def send(title, message, tags=(), priority=3, click=None):
        if dry:
            print(f"--- {title}\n{message}\n")
            return True
        topic = os.environ.get("NTFY_TOPIC", "").strip()
        hook = os.environ.get("DISCORD_WEBHOOK", "").strip()
        if not topic and not hook:
            print("VIRHE: aseta NTFY_TOPIC tai DISCORD_WEBHOOK, muuten ilmoituksia ei lähetetä.",
                  file=sys.stderr)
            print(f"--- {title}\n{message}\n")
            return False
        ok = False
        if topic:
            payload = {"topic": topic, "title": title, "message": message,
                       "priority": priority, "tags": list(tags)}
            if click:
                payload["click"] = click
            try:
                http_json(os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/") + "/", payload)
                ok = True
            except RuntimeError as e:
                print(f"ntfy-virhe: {e}", file=sys.stderr)
        if hook:
            try:
                http_json(hook, {"content": f"**{title}**\n{message}"[:1990]})
                ok = True
            except RuntimeError as e:
                print(f"Discord-virhe: {e}", file=sys.stderr)
        if ok:
            print(f"Lähetetty: {title}")
        return ok
    return send


# ---------- hinnat ----------

def resolve_ids(items, state, now, force=False):
    """Hakee esineiden ID:t nimen perusteella Wikin listasta ja muistaa ne.
    Palauttaa nimet, jotka eivät löytyneet ensimmäistä kertaa."""
    known = state.setdefault("idt", {})
    missing = state.setdefault("eiloydy", {})
    todo = [it for it in items if it["id"] is None and norm(it["name"]) not in known
            and (force or now - missing.get(norm(it["name"]), {}).get("aika", 0) > RECHECK)]
    new = []
    if todo:
        mapping = http_json(f"{API}/mapping")
        by_norm = {norm(m["name"]): m for m in mapping if "name" in m and "id" in m}
        for it in todo:
            key = norm(it["name"])
            if key in by_norm:
                known[key] = by_norm[key]["id"]
                missing.pop(key, None)
            else:
                if key not in missing:
                    new.append(it["name"])
                close = difflib.get_close_matches(key, list(by_norm), n=3, cutoff=0.6)
                missing[key] = {"aika": int(now), "ehdotus": [by_norm[c]["name"] for c in close]}
    names = {norm(it["name"]) for it in items}
    for table in (known, missing):
        for key in [k for k in table if k not in names]:
            del table[key]
    for it in items:
        if it["id"] is None:
            it["id"] = known.get(norm(it["name"]))
    return new


def problem_lines(items, state):
    out = []
    for it in items:
        if it["id"] is None:
            guess = state.get("eiloydy", {}).get(norm(it["name"]), {}).get("ehdotus") or []
            out.append(f"Ei löytynyt Wikistä: {it['name']}"
                       + (f" (tarkoititko {' / '.join(guess)}?)" if guess else ""))
    return out


def price_info(row, now):
    if not row:
        return None
    high, low = row.get("high"), row.get("low")
    vals = [v for v in (high, low) if v]
    if not vals:
        return None
    times = [t for t in (row.get("highTime"), row.get("lowTime")) if t]
    return {"mid": round(sum(vals) / len(vals)), "high": high, "low": low,
            "age_h": (now - max(times)) / 3600 if times else None}


def price_line(p):
    s = f"Hinta {gp(p['mid'])}"
    if p["high"] and p["low"]:
        s += f" (instabuy {gp(p['high'])} / instasell {gp(p['low'])})"
    if p["age_h"] is not None and p["age_h"] >= OLD_HOURS:
        s += f"\nViimeisin kauppa {p['age_h']:.0f} h sitten, hinta voi olla vanha."
    return s


def is_hit(direction, price, threshold):
    return price <= threshold if direction == "alle" else price >= threshold


# ---------- hälytykset ja tilanne ----------

def alert_text(it, p, fired):
    parts = []
    for direction in ("alle", "yli"):
        limits = [gp(t) for d, t, _, _ in fired if d == direction]
        if limits:
            parts.append(f"{direction} {' ja '.join(limits)}")
    title = f"{it['name']} {', '.join(parts)}"
    lines = [price_line(p)]
    for d, t, raw, _ in fired:
        if raw.endswith("%"):
            lines.append(f"Raja {raw} ostohinnasta {gp(it['osto'])} = {gp(t)}")
    r = pnl(it, p["mid"])
    if r:
        lines.append(f"Positio {gp(it['kpl'])} kpl: {sgp(r[0])} ({r[1]:+.1f} %) verojen jälkeen")
    if it["huom"]:
        lines.append(it["huom"])
    tag = "chart_with_downwards_trend" if fired[0][0] == "alle" else "chart_with_upwards_trend"
    return title, "\n".join(lines), [tag]


def check(items, prices, state, now, send, rose=None):
    """Lähettää hälytyksen rajoista, jotka ylittyivät tai alittuivat tällä kertaa.
    Esineet, joiden yli-raja laukesi, lisätään joukkoon `rose`."""
    active = state.setdefault("aktiiviset", {})
    keys_now = set()
    all_sent = True
    for it in items:
        if it["id"] is None:
            continue
        rules = [(d, t, raw, f"{it['id']}|{d}|{t}") for d, t, raw in it["rules"]]
        keys_now.update(r[3] for r in rules)
        p = price_info(prices.get(str(it["id"])), now)
        if not p:
            print(f"{it['name']}: ei hintaa")
            continue
        print(f"{it['name']}: {gp(p['mid'])}" + "".join(f" | {d} {gp(t)}" for d, t, _, _ in rules))
        fired = []
        for d, t, raw, key in rules:
            if is_hit(d, p["mid"], t):
                if key not in active:
                    fired.append((d, t, raw, key))
            elif key in active:
                back = p["mid"] >= t * (1 + REARM) if d == "alle" else p["mid"] <= t * (1 - REARM)
                if back:
                    del active[key]
        if fired:
            title, body, tags = alert_text(it, p, fired)
            if send(title, body, tags=tags, priority=4, click=CHART.format(it["id"])):
                for *_, key in fired:
                    active[key] = {"aika": int(now), "hinta": p["mid"]}
                if rose is not None and any(d == "yli" for d, *_ in fired):
                    rose.add(str(it["id"]))
            else:
                all_sent = False
    for key in [k for k in active if k not in keys_now]:
        del active[key]
    return all_sent


# ---------- piikit ----------

def local_time(ts):
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(os.environ.get("HALYTYS_TZ", "Europe/Helsinki"))
    except Exception:  # aikavyöhyketietoa ei ole: UTC
        tz = datetime.timezone.utc
    return datetime.datetime.fromtimestamp(ts, tz).strftime("%d.%m. klo %H.%M")


def round_offer(x):
    """Myyntitarjous alaspäin kolmeen merkitsevään numeroon: 239 412 000 -> 239 000 000."""
    x = int(x)
    if x <= 0:
        return 0
    step = 10 ** max(0, len(str(x)) - 3)
    return x // step * step


def detect_spike(points, latest_row, threshold_pct, since):
    """Etsii piikin hetkestä `since` alkaen. Vertailukohta on sitä vanhempien
    5 minuutin keskihintojen mediaani. Palauttaa piikin tiedot tai None."""
    def mid(p):
        vals = [v for v in (p.get("avgHighPrice"), p.get("avgLowPrice")) if v]
        return sum(vals) / len(vals) if vals else None

    base = sorted(m for m in (mid(p) for p in points if (p.get("timestamp") or 0) < since) if m)
    if len(base) < 6:
        return None
    half = len(base) // 2
    median = base[half] if len(base) % 2 else (base[half - 1] + base[half]) / 2
    # Kohinasuoja: jos hinta heiluu muutenkin paljon, kynnys nousee.
    devs = sorted(abs(m / median - 1) * 100 for m in base)
    threshold = max(threshold_pct, 2 * devs[int(len(devs) * 0.9)])
    peaks = [(p["avgHighPrice"], p["timestamp"]) for p in points
             if (p.get("timestamp") or 0) >= since and p.get("avgHighPrice")
             and (p.get("highPriceVolume") or 0) > 0]
    if latest_row and latest_row.get("high") and (latest_row.get("highTime") or 0) >= since:
        peaks.append((latest_row["high"], latest_row["highTime"]))
    if not peaks:
        return None
    peak, ts = max(peaks)
    if peak < median * (1 + threshold / 100):
        return None
    return {"huippu": int(peak), "aika": int(ts), "mediaani": int(median), "kynnys": threshold}


def spike_text(it, s, p):
    pct = (s["huippu"] / s["mediaani"] - 1) * 100
    title = f"Piikki: {it['name']} {gp(s['huippu'])} (+{pct:.1f} %)"
    lines = [f"Hinta kävi {gp(s['huippu'])} {local_time(s['aika'])}. "
             f"Vuorokauden mediaani oli {gp(s['mediaani'])}."]
    if p:
        lines.append(f"Nyt hinta on {gp(p['mid'])}"
                     + (f" (pikamyynti {gp(p['low'])})." if p["low"] else "."))
    if it["osto"] and it["kpl"]:
        still_high = p and p["mid"] >= s["mediaani"] * (1 + s["kynnys"] / 200)
        if still_high:
            price = p["low"] or p["mid"]
            r = pnl(it, price)
            advice = f"piikki on yhä päällä. Myynti nyt noin {gp(price)} hintaan"
        else:
            price = round_offer(s["mediaani"] + 0.8 * (s["huippu"] - s["mediaani"]))
            r = pnl(it, price)
            advice = (f"piikki ehti laskea. Jätä myyntitarjous {gp(price)}, niin se voi täyttyä "
                      f"seuraavassa piikissä. Myynti sillä hinnalla")
        if r[0] > 0:
            lines.append(f"Myyntiehdotus: {advice} antaisi verojen jälkeen {sgp(r[0])} ({r[1]:+.1f} %).")
        else:
            lines.append(f"Piikkikin jää verojen jälkeen alle ostohinnan ({sgp(r[0])}), "
                         "joten myynti ei vielä kannata.")
    else:
        lines.append("Seurantaesine, ei positiota.")
    return title, "\n".join(lines)


def spike_check(items, prices, state, now, send, skip=frozenset()):
    """Lähettää hälytyksen yllättävän suurista hintapiikeistä viimeisten tuntien ajalta.
    Esineistä joukossa `skip` (yli-raja jo hälytti) piikki vain kirjataan muistiin."""
    since = now - SPIKE_HOURS * 3600
    seen = state.setdefault("piikit", {})
    watched = set()
    all_sent = True
    for it in items:
        if it["id"] is None or not it["piikki"]:
            continue
        key = str(it["id"])
        watched.add(key)
        try:
            data = http_json(f"{API}/timeseries?timestep=5m&id={it['id']}")
        except RuntimeError as e:
            print(f"{it['name']}: piikkidataa ei saatu ({e})")
            continue
        points = data.get("data", []) if isinstance(data, dict) else (data or [])
        row = prices.get(key)
        s = detect_spike(points, row, it["piikki"], since)
        if not s:
            continue
        prev = seen.get(key)
        if prev and (s["aika"] <= prev["aika"] or (now - prev["lahetetty"] < SPIKE_COOLDOWN
                                                     and s["huippu"] < prev["huippu"] * 1.02)):
            continue
        if key in skip:
            seen[key] = {"aika": s["aika"], "huippu": s["huippu"], "lahetetty": int(now)}
            continue
        title, body = spike_text(it, s, price_info(row, now))
        if send(title, body, tags=["zap"], priority=4, click=CHART.format(it["id"])):
            seen[key] = {"aika": s["aika"], "huippu": s["huippu"], "lahetetty": int(now)}
        else:
            all_sent = False
    for key in [k for k in seen if k not in watched]:
        del seen[key]
    return all_sent


def summary(items, prices, now):
    lines, total, cost = [], 0, 0
    for it in items:
        p = price_info(prices.get(str(it["id"])), now) if it["id"] is not None else None
        if not p:
            lines.append(f"{it['name']}: ei hintaa")
            continue
        line = f"{it['name']} {gp(p['mid'])}"
        r = pnl(it, p["mid"])
        if r:
            total += r[0]
            cost += it["osto"] * it["kpl"]
            line += f" · {sgp(r[0])} ({r[1]:+.1f} %)"
        for d, t, _ in it["rules"]:
            if is_hit(d, p["mid"], t):
                line += f" · HÄLYTYS {d} {gp(t)}"
            elif abs(p["mid"] - t) <= t * NEAR:
                line += f" · lähellä rajaa {d} {gp(t)}"
        lines.append(line)
    title = "OSRS-salkku"
    if cost:
        title += f" {sgp(total)} ({total / cost * 100:+.1f} %)"
    lines.append("Voitot verojen jälkeen, kassa ei mukana.")
    return title, "\n".join(lines)


# ---------- ajo ----------

def run_once(mode, args, send):
    items = load_config(args.asetukset)
    state_path = Path(args.tilatiedosto)
    state = load_state(state_path)
    before = json.dumps(state, sort_keys=True)
    now = time.time()
    ok = True
    try:
        new_problems = resolve_ids(items, state, now, force=(mode == "testi"))
        prices = http_json(f"{API}/latest")["data"]
    except (RuntimeError, KeyError, TypeError) as e:
        print(f"Hintojen haku epäonnistui: {e}", file=sys.stderr)
        if mode == "testi":
            ok = send("Testi: ilmoitus toimii", f"Hinta-API ei kuitenkaan vastannut: {e}",
                      tags=["warning"])
        elif mode == "tarkistus":
            state["virheet"] = state.get("virheet", 0) + 1
            if state["virheet"] == FAIL_WARN:
                send("Hinta-API ei vastaa",
                     f"Hinnat eivät ole tulleet {FAIL_WARN} kertaa peräkkäin. Viimeisin virhe: {e}",
                     tags=["warning"])
        else:
            ok = False
    else:
        state["virheet"] = 0
        problems = problem_lines(items, state)
        if mode == "tarkistus":
            if new_problems:
                ok &= send("Tarkista alerts.json", "\n".join(problems), tags=["warning"])
            rose = set()
            ok &= check(items, prices, state, now, send, rose)
            ok &= spike_check(items, prices, state, now, send, skip=rose)
        else:
            title, body = summary(items, prices, now)
            if problems:
                body += "\n" + "\n".join(problems)
            if mode == "testi":
                body = f"{title}\n{body}"
                title = "Testi: hälytys toimii"
            ok = send(title, body, tags=["white_check_mark" if mode == "testi" else "moneybag"])
    if not args.kuiva and json.dumps(state, sort_keys=True) != before:
        save_state(state_path, state)
    return 0 if ok else 1


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except AttributeError:
            pass
    ap = argparse.ArgumentParser(description="OSRS-hintahälytys (hinnat: OSRS Wiki)")
    ap.add_argument("--tila", choices=["tarkistus", "tilanne", "testi"], default="tarkistus",
                    help="tarkistus (oletus), tilanne tai testi")
    ap.add_argument("--silmukka", type=int, metavar="SEK",
                    help="tarkista uudelleen näin monen sekunnin välein (vähintään 60)")
    ap.add_argument("--kuiva", action="store_true",
                    help="tulosta viestit, älä lähetä äläkä tallenna tilaa")
    ap.add_argument("--asetukset", default=str(HERE / "alerts.json"))
    ap.add_argument("--tilatiedosto", default=str(HERE / "state.json"))
    args = ap.parse_args(argv)
    send = make_sender(args.kuiva)

    if args.silmukka:
        wait = max(60, args.silmukka)
        print(f"Tarkistan {wait} s välein. Lopeta painamalla Ctrl+C.")
        try:
            while True:
                try:
                    run_once("tarkistus", args, send)
                except ConfigError as e:
                    print(f"VIRHE: {e}", file=sys.stderr)
                time.sleep(wait)
        except KeyboardInterrupt:
            return 0

    try:
        return run_once(args.tila, args, send)
    except ConfigError as e:
        print(f"VIRHE: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
