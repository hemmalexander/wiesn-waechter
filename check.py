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
    "ÄNDERUNG": ("ℹ️", "Neue Infos zur Reservierung", "Der Text zur Reservierung hat sich geändert."),
}


def line_id(l):
    return hashlib.sha1(l.lower().encode()).hexdigest()[:12]


def main():
    if os.environ.get("TESTMAIL") == "true":
        send_mail("Wiesn-Wächter: Testmail", "Wenn du das liest, kommen Wächter-Meldungen direkt bei dir an.")
        return
    only = sys.argv[1] if len(sys.argv) > 1 else None  # "gross" oder "klein"
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    changes = []
    for row in (ROOT / "zelte.tsv").read_text().splitlines():
        if not row.strip():
            continue
        group, name, url = row.split("\t")
        if only and group != only:
            continue
        old = state.get(url) or {}
        try:
            text = fetch_text(url)
        except Exception as e:  # Seite down: merken, aber nicht melden
            print(f"FEHLER {name}: {e}")
            old.update(name=name, error=str(e)[:200], errors=old.get("errors", 0) + 1)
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
                if line_id(l) in seen or not RELEVANT.search(l):
                    continue
                prev = lines[k - 1] if k and line_id(lines[k - 1]) in seen and len(lines[k - 1]) < 120 else None
                new.append((prev, l))
            if new:
                plain = [l for _, l in new]
                ctx = [f"{p} {l}" if p else l for p, l in new]
                if sum(bool(WEEKDAY_OPTION.match(l)) for l in plain) >= 2:
                    kind = "OFFEN"
                else:
                    kind = classify(ctx)
                changes.append((kind, name, url, new))
            seen |= {line_id(l) for l in lines}
        state[url] = {"name": name, "hash": hashlib.sha256(text.encode()).hexdigest(), "text": text,
                      "seen": sorted(seen)[-5000:], "error": None, "errors": 0}
        print(f"ok {name}")
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1))
    if not changes:
        return
    rank = {"OFFEN": 0, "SPONTAN": 1, "DATUM": 2, "ÄNDERUNG": 3}
    changes.sort(key=lambda c: rank[c[0]])
    kind0, name0, _, new0 = changes[0]
    emoji, title, _ = KIND_TEXT[kind0]
    first = (new0[0][0] + " " if new0[0][0] else "") + new0[0][1]
    more = f" (+{len(changes) - 1} weitere)" if len(changes) > 1 else ""
    subject = f"{emoji} Wiesn: {name0} – {title}{more}"
    parts = []
    for kind, name, url, new in changes:
        e, t, expl = KIND_TEXT[kind]
        shown = new[:12]
        body_lines = [f"{e} {name}: {t}", expl, "", "Neu auf der Seite:"]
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
