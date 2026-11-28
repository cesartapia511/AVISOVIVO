"""Catálogo de hechos publicados, sin interpretar vigencia ni disponibilidad."""

import hashlib
import re
import unicodedata
from urllib.parse import urljoin, urlsplit

from collector.scraper_schedules import ARTICLE, TITLE, text

FORMATS = {"transport", "older_people", "disability", "attractions"}
CLOCK = r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b"


def fold(value):
    return "".join(c for c in unicodedata.normalize("NFKD", value.casefold()) if not unicodedata.combining(c))


def entry(source, now, category, name, key, *, url=None, action, limitation, **facts):
    url = url or source["url"]
    identifier = hashlib.sha256((url.rstrip("/") + "|" + fold(key)).encode()).hexdigest()[:24]
    return {
        "id": identifier, "name": name, "category": category, "city": "Tarija",
        "source_name": source["name"], "source_url": url, "catalog_url": source["url"],
        "fetched_at": now.isoformat(timespec="seconds"), "published_at": None,
        "review_status": "pending", "processing_method": "deterministic",
        "data_status": "habitual_publicado", "action": action, "limitation": limitation, **facts,
    }


def table_rows(table):
    carried = {}
    for markup in re.findall(r"<tr\b[^>]*>(.*?)</tr>", table, re.I | re.S):
        cells = {i: value for i, (value, _) in carried.items()}
        carried = {i: (value, count - 1) for i, (value, count) in carried.items() if count > 1}
        column = 0
        for attrs, raw in re.findall(r"<t[dh]\b([^>]*)>(.*?)</t[dh]>", markup, re.I | re.S):
            spans = {}
            for name in ("rowspan", "colspan"):
                match = re.search(rf'\b{name}\s*=\s*["\x27]?(\d+)', attrs, re.I)
                spans[name] = min(32, max(1, int(match[1]))) if match else 1
            value = text(raw)
            for _ in range(spans["colspan"]):
                while column in cells:
                    column += 1
                cells[column] = value
                if spans["rowspan"] > 1:
                    carried[column] = value, spans["rowspan"] - 1
                column += 1
        if cells:
            yield [cells.get(i, "") for i in range(max(cells) + 1)]


def transport(body, source, now):
    for table in re.findall(r"<table\b[^>]*>(.*?)</table>", body, re.I | re.S):
        rows = iter(table_rows(table))
        headers = [fold(cell) for cell in next(rows, [])]
        buses = headers[:6] == ["lugar", "empresa", "telefono", "horario", "precio referencial", "horario/atencion"]
        local = len(headers) == 4 and headers[1] == "destino" and "salida" in headers[3]
        if not (buses or local):
            continue
        for row in rows:
            if buses and len(row) == 6:
                destination, operator, contact, schedule, price, _ = row
                destination = re.sub(r"^de\s+tarija\s+a\s+", "", destination, flags=re.I).strip()
                departures = list(dict.fromkeys(value.zfill(5) for value in re.findall(CLOCK, schedule)))
                terminal = ""
            elif local and len(row) == 4:
                operator, destination, price, terminal = row
                found = re.search(r"\b(?:telf?\.?|cel\.?)\s*([\d /–-]+)$", operator, re.I)
                contact = found[1].strip() if found else ""
                operator = operator[:found.start()].strip() if found else operator
                departures = []
            else:
                continue
            if not destination or not operator or not any((departures, terminal, re.search(r"\d", price))):
                continue
            key = " | ".join((destination, operator, terminal))
            yield entry(
                source, now, "transporte", f"{destination} · {operator}", key,
                destination=destination, operator=operator, departure_times=departures or None,
                reference_price=price if re.search(r"\d", price) else None,
                contact=contact.strip()[:100] or None, location=terminal or None,
                action="Confirma punto de salida, horario, tarifa y cupos con el operador antes de viajar.",
                limitation="Horario publicado y tarifa referencial. La fuente no confirma precios vigentes ni disponibilidad.",
            )


def section(body, label):
    start = re.search(r"<h2\b[^>]*>(.*?)</h2>", body, re.I | re.S)
    if not start or label not in fold(text(start[1])):
        matches = re.finditer(r"<h2\b[^>]*>(.*?)</h2>", body, re.I | re.S)
        start = next((match for match in matches if label in fold(text(match[1]))), None)
    if not start:
        return ""
    return re.split(r"<footer\b", body[start.start():], maxsplit=1, flags=re.I)[0]


def social(body, source, now):
    old = source["format"] == "older_people"
    block = section(body, "club terapeutico" if old else "bono mensual")
    if not block:
        return
    content = text(block)
    limit = "La ficha no acredita cambios recientes, disponibilidad ni elegibilidad individual."
    if old:
        listing = re.search(r"servicios gratuitos\s*:", block, re.I)
        items = re.findall(r"<li\b[^>]*>(.*?)</li>", block[listing.end():], re.I | re.S)[:6] if listing else []
        address = re.search(r"Direccion\s*:\s*(.*?plaza del chaqueño)", content, re.I)
        phone = re.search(r"\b(\d{7,8})\s+Adulto Mayor\b", content, re.I)
        yield entry(
            source, now, "servicios_sociales", "Club Terapéutico del Adulto Mayor", "club-adulto-mayor",
            audience="personas_adultas_mayores", services=[text(item) for item in items] or None,
            location=address[1] if address else None, hours_published=None, requirements=None,
            is_free="servicios gratuitos" in fold(content), contact=phone[1] if phone else None,
            action="Consulta al municipio los horarios, requisitos y cupos antes de asistir.", limitation=limit,
        )
    else:
        point = re.search(r"punto de pago\s*:?\s*(.*?)[.]?\s+horario\s*:\s*(\d{1,2}:\d{2}\s*a\s*\d{1,2}:\d{2})", content, re.I)
        phone = re.search(r"mayor información\s*([\d-]+(?:\s*\(int\.\s*\d+\))?)", content, re.I)
        access = ["Consulta por pago a domicilio."] if "pago del bono a domicilio" in fold(content) else None
        eligibility = ["La ficha menciona discapacidad grave o muy grave."] if "grave y muy grave" in fold(content) else None
        yield entry(
            source, now, "servicios_sociales", "Orientación sobre el bono municipal por discapacidad", "orientacion-bono",
            audience="personas_con_discapacidad", services=["Orientación sobre el bono municipal"],
            location=point[1] if point else None, hours_published=point[2] if point else None,
            requirements=eligibility, access_modes=access, is_free=None, contact=phone[1] if phone else None,
            action="Confirma requisitos, fechas, punto de pago y modalidad con el municipio.", limitation=limit,
        )


def attractions(body, source, now):
    for card in ARTICLE.findall(body):
        match = TITLE.search(card)
        if not match:
            continue
        name = text(match[2])
        url = urljoin(source["url"], match[1])
        if not name or urlsplit(url).hostname != urlsplit(source["url"]).hostname or not url.startswith("https://"):
            continue
        content = re.split(r"\b(?:Presentaci[oó]n|Reseña)\b", text(card[match.end():]), maxsplit=1)[0]
        fields = {}
        labels = list(re.finditer(r"\b(Direcci[oó]n|Tel[eé]fono|Entrada|Horarios?)\b\s*:?\s*", content, re.I))
        for index, label in enumerate(labels):
            end = labels[index + 1].start() if index + 1 < len(labels) else len(content)
            fields[fold(label[1])] = content[label.end():end].strip().rstrip("… ")[:240] or None
        address = fields.get("direccion")
        hours = fields.get("horarios") or fields.get("horario")
        admission = fields.get("entrada")
        if not any((address, hours, admission)):
            continue
        yield entry(
            source, now, "recreacion", name, "lugar",
            url=url, location=address, hours_published=hours, admission_published=admission,
            is_free=True if admission and re.search(r"gratuit|entrada libre", admission, re.I) else None,
            reservation_required=True if re.search(r"\bcon reserva\b", content, re.I) else None,
            requirements=["La ficha menciona carnet vigente para la tarifa estudiantil."]
            if "carnet vigente" in fold(content) else None,
            action="Consulta la ficha oficial y confirma horarios, acceso y cambios antes de salir.",
            limitation="Información publicada, sin verificación de apertura efectiva ni de cambios recientes.",
        )


def catalog(body, source, now):
    parser = transport if source["format"] == "transport" else attractions if source["format"] == "attractions" else social
    return list(parser(body, source, now))
