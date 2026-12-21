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


def main():
    if os.environ.get("TESTMAIL") == "true":
        send_mail("Wiesn-Wächter: Testmail", "Wenn du das liest, kommen Wächter-Meldungen direkt bei dir an.")
        return
    only = sys.argv[1] if len(sys.argv) > 1 else None  # "gross" oder "klein"
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    first_run = not state
    changes = []
    for line in (ROOT / "zelte.tsv").read_text().splitlines():
        if not line.strip():
            continue
        group, name, url = line.split("\t")
        if only and group != only:
            continue
        old = state.get(url)
        try:
            text = fetch_text(url)
        except Exception as e:  # Seite down: merken, aber nicht als Änderung melden
            print(f"FEHLER {name}: {e}")
            if old:
                old["error"] = str(e)[:200]
                old["errors"] = old.get("errors", 0) + 1
            else:
                state[url] = {"name": name, "hash": "", "text": "", "error": str(e)[:200], "errors": 1}
            continue
        h = hashlib.sha256(text.encode()).hexdigest()
        if old and not old["hash"]:  # Seite war bisher nie erreichbar, jetzt schon
            changes.append(("OFFEN" if KEYWORDS.search(text) else "ÄNDERUNG", name, url, ["Seite ist jetzt erreichbar:"] + text.splitlines()[:40]))
        elif old and old["hash"] != h:
            diff = [d for d in difflib.unified_diff(old["text"].splitlines(), text.splitlines(), lineterm="", n=0)
                    if d[:1] in "+-" and not d.startswith(("+++", "---"))]
            kind = classify([d for d in diff if d.startswith("+")])
            changes.append((kind, name, url, diff[:40]))
        state[url] = {"name": name, "hash": h, "text": text, "error": None, "errors": 0}
        print(f"ok {name}")
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1))
    if first_run:
        hot = [f"{v['name']}: {u}" for u, v in state.items() if KEYWORDS.search(v["text"])]
        send_mail("Wiesn-Wächter läuft – Seiten mit Hinweis auf 2027/offen",
                  "Diese Seiten erwähnen schon 2027 oder Verfügbarkeit:\n" + "\n".join(hot))
        return
    if not changes:
        return
    rank = {"OFFEN": 0, "SPONTAN": 1, "DATUM": 2, "ÄNDERUNG": 3}
    label = {"OFFEN": "🍺 BUCHBAR", "SPONTAN": "🎟️ Restplätze/spontan", "DATUM": "📅 Termin angekündigt", "ÄNDERUNG": "Änderung"}
    changes.sort(key=lambda c: rank[c[0]])
    top = changes[0][0]
    subject = (f"{label[top]}: " + ", ".join(c[1] for c in changes if c[0] == top))[:150]
    body = "\n\n".join(f"[{label[kind]}] {name}\n{url}\n" + "\n".join(diff) for kind, name, url, diff in changes)
    send_mail(subject, body)


if __name__ == "__main__":
    main()
