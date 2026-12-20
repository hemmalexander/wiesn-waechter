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
    return "\n".join(lines)


def send_mail(subject, body):
    user, pw, to = os.environ.get("GMAIL_USER"), os.environ.get("GMAIL_APP_PASSWORD"), os.environ.get("MAIL_TO")
    if not (user and pw and to):
        # Ohne Gmail-Passwort: GitHub-Issue anlegen, GitHub schickt dann die Mail
        token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
        if token and repo:
            req = urllib.request.Request(f"https://api.github.com/repos/{repo}/issues", method="POST",
                data=json.dumps({"title": subject, "body": body[:60000]}).encode(),
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
            urllib.request.urlopen(req, timeout=30)
        print(subject + "\n" + body)
        return
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = subject, user, to
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(user, pw)
        s.send_message(msg)


def main():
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
        try:
            text = fetch_text(url)
        except Exception as e:  # Seite down: nicht als Änderung melden
            print(f"FEHLER {name}: {e}")
            continue
        h = hashlib.sha256(text.encode()).hexdigest()
        old = state.get(url)
        if old and old["hash"] != h:
            diff = [d for d in difflib.unified_diff(old["text"].splitlines(), text.splitlines(), lineterm="", n=0)
                    if d[:1] in "+-" and not d.startswith(("+++", "---"))]
            hot = any(KEYWORDS.search(d) for d in diff if d.startswith("+"))
            changes.append((hot, name, url, diff[:40]))
        state[url] = {"name": name, "hash": h, "text": text}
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
    changes.sort(key=lambda c: not c[0])
    hot_names = [c[1] for c in changes if c[0]]
    subject = ("🍺 WIESN: " + ", ".join(hot_names) if hot_names else "Wiesn-Wächter: Änderung bei " + ", ".join(c[1] for c in changes))[:150]
    body = "\n\n".join(f"{'!!! ' if hot else ''}{name}\n{url}\n" + "\n".join(diff) for hot, name, url, diff in changes)
    send_mail(subject, body)


if __name__ == "__main__":
    main()
