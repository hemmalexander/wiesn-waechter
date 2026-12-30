"""Ausfall-Wächter: läuft getrennt vom eigentlichen Wächter.

Schaut, wann der Wächter zuletzt geprüft hat (state/heartbeat.txt). Ist das zu lange her,
gibt es eine Mail und der Wächter wird neu angestoßen. Läuft er wieder, kommt eine Entwarnung.
"""
import datetime
import json
import os
import urllib.request

from check import FOOTER, ROOT, send_mail

STALE_MIN = 45
TITLE = "⚠️ Wiesn-Wächter steht"


def gh(path, method="GET", data=None):
    req = urllib.request.Request(f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/{path}",
                                 method=method, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                                          "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read()
        return json.loads(body) if body else None


def main():
    hb = ROOT / "state" / "heartbeat.txt"
    now = datetime.datetime.now(datetime.timezone.utc)
    if hb.exists():
        last = datetime.datetime.strptime(hb.read_text().strip(), "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.timezone.utc)
    else:
        last = now  # vor dem ersten Herzschlag nichts melden
    age = int((now - last).total_seconds() // 60)
    open_alarms = [i for i in gh("issues?state=open&per_page=50") if i["title"].startswith(TITLE)]
    print(f"Letzte Prüfung vor {age} Min, offene Ausfallmeldungen: {len(open_alarms)}")
    if age > STALE_MIN:
        try:  # Wächter neu anstoßen
            gh("actions/workflows/check.yml/dispatches", "POST", {"ref": "main"})
        except Exception as e:
            print("Neustart fehlgeschlagen:", e)
        if not open_alarms:
            local = (last + datetime.timedelta(hours=1)).strftime("%d.%m. %H:%M")
            send_mail(f"{TITLE} (seit {age} Min keine Prüfung)",
                      f"Der Wächter hat seit {local} Uhr (Winterzeit) keine Zeltseite mehr geprüft.\n"
                      "Ich habe versucht, ihn neu zu starten. Wenn er wieder läuft, kommt eine Entwarnung.\n"
                      "Bis dahin bekommst du KEINE Meldungen zu den Zelten.\n\n" + FOOTER)
    elif open_alarms:
        for i in open_alarms:
            gh(f"issues/{i['number']}", "PATCH", {"state": "closed"})
        send_mail("✅ Wiesn-Wächter läuft wieder",
                  f"Der Wächter prüft wieder alle 5 Minuten (letzte Prüfung vor {age} Min).\n\n" + FOOTER)


if __name__ == "__main__":
    main()
