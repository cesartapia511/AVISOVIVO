"""Extrae hechos de las fichas públicas de Tarija Turismo."""

import hashlib
import re
from datetime import datetime, time, timedelta
from html import unescape
from urllib.parse import urljoin, urlsplit

ARTICLE = re.compile(r"<article\b[^>]*>(.*?)</article>", re.I | re.S)
TITLE = re.compile(r"""<h2\b[^>]*class="entry-title"[^>]*>\s*<a\b[^>]*href=["']([^"']+)["'][^>]*>(.*?)</a>\s*</h2>""", re.I | re.S)
CLOCK = r"(?:[01]?\d|2[0-3]):[0-5]\d"
RANGE = re.compile(
    rf"(?P<opens>{CLOCK})\s*(?:[–—-]|\ba\b)\s*(?P<closes>{CLOCK})"
    rf"(?:\s*[,;]?\s*[úu]ltima\s+(?:entrada|hora\s+de\s+ingreso)\s*:?\s*(?P<entry>{CLOCK}))?",
    re.I,
)
WEEKDAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
DAY = r"lunes|martes|mi[eé]rcoles|jueves|viernes|s[áa]bados?|domingos?"
DAY_GROUP = re.compile(rf"\b(?P<first>{DAY})\b(?:\s+(?P<join>a|y)\s+(?P<last>{DAY})\b)?", re.I)


def text(html):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def weekday(value):
    value = value.casefold().rstrip("s") if value.casefold() in {"sábados", "sabados", "domingos"} else value.casefold()
    return WEEKDAYS.index({"sabado": "sábado", "miercoles": "miércoles"}.get(value, value)) + 1


def parse_windows(hours):
    groups = list(DAY_GROUP.finditer(hours))
    blocks = [(None, hours[:groups[0].start()] if groups else hours)]
    for index, group in enumerate(groups):
        first = weekday(group["first"])
        last = weekday(group["last"]) if group["last"] else first
        if group["join"] and group["join"].casefold() == "a":
            days = [((first - 1 + i) % 7) + 1 for i in range((last - first) % 7 + 1)]
        else:
            days = sorted({first, last})
        blocks.append((days, hours[group.end():groups[index + 1].start() if index + 1 < len(groups) else len(hours)]))
    return [
        {"days": days, "opens_at": match["opens"].zfill(5), "closes_at": match["closes"].zfill(5),
         "last_entry_at": match["entry"].zfill(5) if match["entry"] else None}
        for days, block in blocks for match in RANGE.finditer(block)
        if match["opens"].zfill(5) != match["closes"].zfill(5)
    ]


def temporal_schedule(windows, now):
    if not windows or any(not window["days"] for window in windows):
        return "insufficient_information", None, None
    intervals = []
    for offset in range(-1, 8):
        day = now.date() + timedelta(days=offset)
        for window in windows:
            if day.isoweekday() not in window["days"]:
                continue
            opens = datetime.combine(day, time.fromisoformat(window["opens_at"]), now.tzinfo)
            closes = datetime.combine(day, time.fromisoformat(window["closes_at"]), now.tzinfo)
            intervals.append((opens, closes + timedelta(days=int(closes <= opens))))
    status = "open_by_schedule" if any(start <= now < end for start, end in intervals) else "closed_by_schedule"
    next_open = min((start for start, _ in intervals if start > now), default=None)
    next_close = min((end for _, end in intervals if end > now), default=None)
    return status, next_open.isoformat() if next_open else None, next_close.isoformat() if next_close else None


def refresh_status(record, now):
    status, opens, closes = temporal_schedule(record["weekly_hours"], now)
    return {**record, "status_by_schedule": status, "status_as_of": now.isoformat(timespec="seconds"),
            "next_open_at": opens, "next_close_at": closes}


def directory(body, source, now):
    for card in ARTICLE.findall(body):
        title = TITLE.search(card)
        if not title:
            continue
        name = text(title[2])
        url = urljoin(source["url"], unescape(title[1]))
        if not name or urlsplit(url).netloc != urlsplit(source["url"]).netloc:
            continue
        details = text(card[title.end():]).split("Reseña", 1)[0]
        heading = re.search(r"\bHorarios?\s*:?\s*", details, re.I)
        windows = parse_windows(details[heading.end():]) if heading else []
        if not windows:
            continue
        address = re.search(r"\bDirecci[oó]n\s*:?\s*(.*?)(?=\s+(?:Tel[eé]fono|Entrada|Horarios?)\b|$)", details, re.I)
        admission = re.search(r"\bEntrada\s*:?\s*(.*?)(?=\s+Horarios?\b|$)", details, re.I)
        cost = admission[1] if admission and re.search(r"\d\s*Bs\b", admission[1], re.I) else None
        if cost:
            cost = re.sub(r"^Reserva\s+\d+\s*HRS?\.?\s*antes\s*", "", cost, flags=re.I)
        reservation = re.search(r"\bReserva\s+(\d+)\s*HRS?\.?\s*antes\b", details, re.I)
        coordination = bool(re.search(r"\bprevia coordinaci[oó]n\b", details, re.I))
        free = bool(admission and re.search(r"\b(?:gratuito|entrada libre)\b", admission[1], re.I))
        requirements = []
        if reservation:
            requirements.append(f"Reserva con {reservation[1]} horas de anticipación.")
        if coordination:
            requirements.append("Coordina la visita previamente.")
        if re.search(r"pr[eé]stamo de libros solo con carnet", details, re.I):
            requirements.append("Para el préstamo de libros se requiere carnet.")
        group = re.search(r"M[ií]nimo:\s*(\d+)\s*personas.*?M[aá]ximo:\s*(\d+)\s*personas", details, re.I)
        if group:
            requirements.append(f"Visitas en grupos de {group[1]} a {group[2]} personas.")
        market = source["format"] == "markets"
        kind = "mercado" if market else name.split(maxsplit=1)[0].casefold()
        record = {
            "id": hashlib.sha256(url.rstrip("/").encode()).hexdigest()[:24],
            "name": name, "category": "mercados" if market else "turismo", "place_type": kind,
            "city": "Tarija", "location": address[1].strip() if address else None,
            "weekly_hours": windows, "schedule_type": "habitual_publicado",
            "source_name": source["name"], "source_url": url, "fetched_at": now.isoformat(timespec="seconds"),
            "review_status": "pending", "processing_method": "deterministic",
            "cost": cost, "is_free": True if free else False if cost else None,
            "reservation_required": True if reservation or coordination else None,
            "requirements": requirements or None, "accessibility": None,
            "target_audiences": ["ciudadania_general", "familias", "trabajadores"] if market
                                else ["ciudadania_general", "turistas", "familias"],
            "action": "Consulta la fuente antes de salir y confirma feriados, cambios y reservas.",
        }
        yield refresh_status(record, now)
