#!/usr/bin/env python3
"""Wiesn-Wächter: prüft die Reservierungsseiten aller Zelte und meldet Änderungen per Mail."""
import difflib
import hashlib
import html
import json
import os
import re
import smtplib
import sys
import urllib.request
from email.mime.text import MIMEText
from pathlib import Path

ROOT = Path(__file__).parent
STATE = ROOT / "state" / "pages.json"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
KEYWORDS = re.compile(r"(2027|jetzt (buchen|reservieren)|reservierung (ist )?(geöffnet|offen|freigeschaltet)|verfügbar|freie (plätze|tische))", re.I)
# Arten von Neuigkeiten, nach Wichtigkeit
KINDS = [
    ("OFFEN", re.compile(r"(jetzt (buchen|reservieren)|(reservierung|portal)\w* (ist )?(jetzt )?(geöffnet|offen|freigeschaltet)|^\+?\s*(oktoberfest|wiesn) 2027\s*$|verbindlich buchen|tisch(e)? (ausw|buch))", re.I)),
    ("SPONTAN", re.compile(r"(restpl[äa]tz|restkontingent|storn|kurzfristig|spontan|last.?minute|wieder (frei|verfügbar)|freie (plätze|tische)|weiterverkauf|tagesreservierung)", re.I)),
    ("DATUM", re.compile(r"((ab|am|voraussichtlich|ab dem)\s+(dem\s+)?(\d{1,2}\.\s*(\d{1,2}\.|januar|februar|märz|april|mai|juni|juli)|anfang|mitte|ende|januar|februar|märz|april|mai|juni|juli|frühjahr)|\d{1,2}\.\d{1,2}\.(20)?27|\d{1,2}[:.]\d{2}\s*uhr)", re.I)),
]


def classify(lines):
    for kind, rx in KINDS:
        if any(rx.search(l) for l in lines):
            return kind
    return "ÄNDERUNG"


def fetch_text(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "de-DE,de;q=0.9"})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read().decode(r.headers.get_content_charset() or "utf-8", "replace")
    raw = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?is)<!--.*?-->", " ", raw)
    text = html.unescape(re.sub(r"(?s)<[^>]+>", "\n", raw))
    lines = [re.sub(r"\s+", " ", l).strip() for l in text.splitlines()]
    # Zeilen ohne Inhalt und typisches Rauschen (Cookie-Banner, Zeitstempel) weglassen
    lines = [l for l in lines if len(l) > 2 and not re.search(r"cookie|\d{1,2}:\d{2}:\d{2}", l, re.I)]
    text = "\n".join(lines)
    if len(text) < 400 and re.search(r"(einen moment bitte|anfrage geprüft|checking your browser|just a moment)", text, re.I):
        raise RuntimeError("Bot-Prüfseite statt Inhalt")  # nicht als Änderung werten
    return text


def send_push(subject, body):
    topic = os.environ.get("NTFY_TOPIC")
    if not topic:
        return
    req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=body[:3500].encode(), method="POST",
                                 headers={"Title": subject.encode("ascii", "ignore").decode().strip() or "Wiesn-Waechter", "Priority": "high"})
    try:
        urllib.request.urlopen(req, timeout=20)
    except Exception as e:
        print("Push fehlgeschlagen:", e)


FOOTER = "—\nWiesn-Wächter · Verlauf: https://github.com/hemmalexander/wiesn-waechter/issues"


def send_mail(subject, body):
    send_push(subject, body)
    # Immer als GitHub-Issue festhalten (Verlauf)
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if token and repo:
        try:
            req = urllib.request.Request(f"https://api.github.com/repos/{repo}/issues", method="POST",
                data=json.dumps({"title": subject, "body": body[:60000]}).encode(),
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
            urllib.request.urlopen(req, timeout=30)
        except Exception as e:
            print("Issue fehlgeschlagen:", e)
    # Direkt an Gmail, wenn das App-Passwort hinterlegt ist
    user, pw, to = os.environ.get("GMAIL_USER"), os.environ.get("GMAIL_APP_PASSWORD"), os.environ.get("MAIL_TO")
    if user and pw and to:
        msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"], msg["From"], msg["To"] = subject, user, to
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
            smtp.login(user, pw)
            smtp.send_message(msg)
    print(subject + "\n" + body)


# Nur Zeilen, die mit Reservierungen zu tun haben, zählen. Shop-Angebote, Bilder usw. werden ignoriert.
RELEVANT = re.compile(r"(reserv|buch|tisch|platz|plätze|kontingent|anfrage|portal|2027|wiesn|oktoberfest|termin|"
                      r"öffn|geöffnet|freigeschaltet|verfügbar|storn|schicht|mittag|abend|stammg|warteliste|"
                      r"januar|februar|märz|april|mai|juni|frühjahr|\d{1,2}\.\d{1,2}\.)", re.I)
# Reine Auswahllisten-Einträge (z. B. Tage im Buchungsportal) gelten als Zeichen für "buchbar", nicht als Termin-Ankündigung
WEEKDAY_OPTION = re.compile(r"^(montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag), \d{1,2}\.\d{1,2}\.\d{4}$", re.I)
KIND_TEXT = {
    "OFFEN": ("🍺", "Jetzt buchbar", "Auf der Seite kann man offenbar reservieren oder anfragen. Schnell selbst nachsehen!"),
    "SPONTAN": ("🎟️", "Restplätze / spontane Tische", "Es tauchen Hinweise auf freie oder zurückgegebene Tische auf."),
    "DATUM": ("📅", "Termin angekündigt", "Das Zelt nennt einen Zeitpunkt, ab dem man reservieren kann."),
    "SCHICHT": ("🍺", "Neue Schicht freigegeben", "Zusätzlich zu bisher ist jetzt eine weitere Tageszeit erwähnt oder buchbar."),
    "ÄNDERUNG": ("ℹ️", "Neue Infos zur Reservierung", "Der Text zur Reservierung hat sich geändert."),
}


DATE_RX = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})\b")


def only_past_dates(l):
    """True, wenn die Zeile Daten enthält und alle davon schon vorbei sind (z. B. Reste der letzten Wiesn)."""
    import datetime
    found = DATE_RX.findall(l)
    if not found:
        return False
    today = datetime.date.today()
    for d, m, y in found:
        y = int(y) + (2000 if len(y) == 2 else 0)
        try:
            if datetime.date(y, int(m), int(d)) >= today:
                return False
        except ValueError:
            return False
    return True


SHIFT_WORDS = [("nachmittags", re.compile(r"nachmittag", re.I)),
               ("mittags", re.compile(r"(?<!nach)mittag", re.I)),
               ("abends", re.compile(r"abend", re.I))]
TIME_RX = re.compile(r"(?<![\d.])([01]?\d|2[0-3])[:.]([0-5]\d)(?![\d.])")
SHIFT_ORDER = ["mittags", "nachmittags", "abends"]


def shifts_in(lines):
    """Tageszeiten aus Wörtern (Mittag/Nachmittag/Abend) oder der Startzeit einer Zeile."""
    out = set()
    for l in lines:
        if re.search(r"\b(kein|keine|nicht|ausgebucht)\b", l, re.I):
            continue  # "keine Abendreservierungen" heißt gerade nicht abends
        words = {name for name, rx in SHIFT_WORDS if rx.search(l)}
        out |= words
        t = TIME_RX.search(l)
        if t and not words:
            h = int(t.group(1))
            if 10 <= h < 14:
                out.add("mittags")
            elif 14 <= h < 17:
                out.add("nachmittags")
            elif h >= 17:
                out.add("abends")
    return out


def fmt_shifts(sh):
    return " + ".join(x for x in SHIFT_ORDER if x in sh)


def line_id(l):
    return hashlib.sha1(l.lower().encode()).hexdigest()[:12]


# Diese Seiten sperren den Wächter bei zu häufigen Abrufen zeitweise.
# Sie werden deshalb nur jeden dritten Durchgang geprüft (alle 15 Min = 4x pro Stunde).
SLOW_HOSTS = ("loewenbraeuzelt.de", "marstall-oktoberfest.de", "wiesnzelt.de", "kalbsbraterei.de")


def slow_due():
    import time
    return int(time.time() // 300) % 3 == 0


DOWN_HOURS = 6  # erst melden, wenn eine Seite so lange am Stück nicht abrufbar ist


def now_iso():
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def report_outages(state, recovered):
    """Eine Mail, wenn Seiten seit Stunden nicht abrufbar sind, und eine, wenn sie wieder gehen."""
    import datetime
    now = datetime.datetime.now(datetime.timezone.utc)
    down = []
    for v in state.values():
        fs = v.get("fail_since")
        if not fs or v.get("down_alerted") or not v.get("error"):
            continue
        since = datetime.datetime.strptime(fs, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
        if now - since >= datetime.timedelta(hours=DOWN_HOURS):
            down.append(v)
    if down:
        body = ["Diese Seiten kann der Wächter seit mehr als %d Stunden nicht abrufen." % DOWN_HOURS,
                "Solange das so ist, bekommst du für sie keine Meldungen. Am besten selbst ab und zu reinschauen.", ""]
        body += [f"  • {v['name']} ({'Bot-Abwehr' if 'Bot' in (v.get('error') or '') else v.get('error')})" for v in down]
        body += ["", "Sobald sie wieder gehen, bekommst du eine Entwarnung.", "", FOOTER]
        send_mail(f"⚠️ Wiesn-Wächter: {len(down)} Seite(n) nicht erreichbar", "\n".join(body))
        for v in down:
            v["down_alerted"] = True
    if recovered:
        send_mail(f"✅ Wiesn-Wächter: wieder erreichbar: {', '.join(recovered)}"[:150],
                  "Diese Seiten werden wieder normal geprüft:\n" + "\n".join(f"  • {n}" for n in recovered)
                  + "\n\nWas sich in der Zwischenzeit geändert hat, wird jetzt nachgemeldet.\n\n" + FOOTER)


def main():
    if os.environ.get("TESTMAIL") == "true":
        send_mail("Wiesn-Wächter: Testmail", "Wenn du das liest, kommen Wächter-Meldungen direkt bei dir an.")
        return
    only = sys.argv[1] if len(sys.argv) > 1 else None  # "gross" oder "klein"
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    changes = []
    recovered = []
    for row in (ROOT / "zelte.tsv").read_text().splitlines():
        if not row.strip():
            continue
        group, name, url = row.split("\t")
        if only and group != only:
            continue
        if any(h in url for h in SLOW_HOSTS) and not slow_due():
            continue
        old = state.get(url) or {}
        try:
            text = fetch_text(url)
        except Exception as e:  # Seite down: merken, aber nicht melden
            print(f"FEHLER {name}: {e}")
            old.update(name=name, error=str(e)[:200], errors=old.get("errors", 0) + 1)
            old.setdefault("fail_since", now_iso())
            old.setdefault("hash", ""); old.setdefault("text", "")
            state[url] = old
            continue
        lines = text.splitlines()
        seen = set(old.get("seen") or [])
        if not seen:
            # Erstes Mal mit dieser Version: alles Bisherige gilt als bekannt, keine Meldung
            seen = {line_id(l) for l in (old.get("text") or "").splitlines() + lines}
        else:
            # Nur Zeilen melden, die auf dieser Seite noch NIE da waren und mit Reservierung zu tun haben.
            # So lösen wechselnde Inhalte (Shop, Slider, hin- und herspringende Portale) keinen Alarm aus.
            new = []
            for k, l in enumerate(lines):
                if line_id(l) in seen or not RELEVANT.search(l) or only_past_dates(l):
                    continue
                prev = lines[k - 1] if k and line_id(lines[k - 1]) in seen and len(lines[k - 1]) < 120 and RELEVANT.search(lines[k - 1]) else None
                new.append((prev, l))
            if new:
                plain = [l for _, l in new]
                ctx = [f"{p} {l}" if p else l for p, l in new]
                if sum(bool(WEEKDAY_OPTION.match(l)) for l in plain) >= 2:
                    kind = "OFFEN"
                else:
                    kind = classify(ctx)
                page_shifts = shifts_in([l for l in lines if RELEVANT.search(l) and not only_past_dates(l)])
                added = page_shifts - set(old.get("shifts", page_shifts))
                if added and kind in ("ÄNDERUNG", "DATUM"):
                    kind = "SCHICHT"
                changes.append((kind, name, url, new, shifts_in(ctx) or page_shifts, added))
            seen |= {line_id(l) for l in lines}
        if old.get("down_alerted"):
            recovered.append(name)
        state[url] = {"name": name, "hash": hashlib.sha256(text.encode()).hexdigest(), "text": text,
                      "seen": sorted(seen)[-5000:], "error": None, "errors": 0,
                      "shifts": sorted(shifts_in([l for l in lines if RELEVANT.search(l) and not only_past_dates(l)]))}
        print(f"ok {name}")
    STATE.parent.mkdir(exist_ok=True)
    report_outages(state, recovered)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1))
    (STATE.parent / "heartbeat.txt").write_text(now_iso() + "\n")  # für den Ausfall-Wächter
    if not changes:
        return
    rank = {"OFFEN": 0, "SCHICHT": 1, "SPONTAN": 2, "DATUM": 3, "ÄNDERUNG": 4}
    changes.sort(key=lambda c: rank[c[0]])
    kind0, name0, _, new0, sh0, add0 = changes[0]
    emoji, title, _ = KIND_TEXT[kind0]
    if kind0 == "SCHICHT":
        title = "jetzt auch " + fmt_shifts(add0)
    more = f" (+{len(changes) - 1} weitere)" if len(changes) > 1 else ""
    when = f" ({fmt_shifts(sh0)})" if sh0 and kind0 != "SCHICHT" else ""
    subject = f"{emoji} Wiesn: {name0} – {title}{when}{more}"
    parts = []
    for kind, name, url, new, sh, added in changes:
        e, t, expl = KIND_TEXT[kind]
        if kind == "SCHICHT":
            t = "jetzt auch " + fmt_shifts(added)
        shown = new[:12]
        body_lines = [f"{e} {name}: {t}", expl,
                      f"Tageszeit: {fmt_shifts(sh) if sh else 'nicht angegeben'}", "", "Neu auf der Seite:"]
        for prev, l in shown:
            body_lines.append(f"  • {prev + ' → ' if prev else ''}{l}")
        if len(new) > len(shown):
            body_lines.append(f"  … und {len(new) - len(shown)} weitere neue Zeilen")
        body_lines += ["", f"Zur Seite: {url}"]
        parts.append("\n".join(body_lines))
    body = ("\n\n" + "─" * 30 + "\n\n").join(parts) + "\n\n—\nWiesn-Wächter · prüft alle 5 Minuten · Verlauf: https://github.com/hemmalexander/wiesn-waechter/issues"
    send_mail(subject[:150], body)


if __name__ == "__main__":
    main()
