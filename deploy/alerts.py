"""File privée des résultats de déploiement, indépendante du processus du bot."""
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from contextlib import closing

STATE = Path("/var/lib/maxxie-films-deploy")
LABEL = {"ok": "✅ Déploiement réussi", "blocked": "⛔ Déploiement bloqué",
         "failed": "❌ Déploiement échoué"}
MANUAL = {
    "controller": ("ok", "Service de déploiement installé. Alertes privées activées."),
    "busy": ("blocked", "Un autre déploiement est en cours."),
    "prepare": ("failed", "Impossible de préparer les fichiers ou les dépendances."),
    "tests": ("blocked", "Les tests du VPS ont échoué, sont incomplets ou ont été ignorés."),
    "install": ("failed", "Échec de l’installation des fichiers ou de la configuration système."),
    "done": ("ok", "Installation manuelle terminée après les deux suites de tests."),
}


def database():
    db = sqlite3.connect(STATE / "notifications.sqlite3", timeout=30)
    db.execute("CREATE TABLE IF NOT EXISTS queue(id INTEGER PRIMARY KEY, message TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS last(id INTEGER PRIMARY KEY, event TEXT)")
    return db


def record(status, reason, sha="", run="", manual=False):
    message = f"{LABEL[status]} · Maxxie Films\nVPS · " + ("installation manuelle" if manual else "main")
    if sha:
        message += f" · {sha[:8]}"
    message += "\n" + reason
    if run:
        message += f"\nhttps://github.com/noahseed/maxxie_films_bot/actions/runs/{run.split('/')[0]}"
    event = json.dumps([sha, run, status, reason])
    with closing(database()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not manual:
            if db.execute("SELECT event FROM last WHERE id=1").fetchone() == (event,):
                return
            db.execute("INSERT OR REPLACE INTO last VALUES (1, ?)", (event,))
        db.execute("INSERT INTO queue(message) VALUES (?)", (message,))


def recipient():
    admins = {int(x) for x in os.environ["ADMIN_USER_IDS"].split(",") if x.strip()}
    target = int(os.getenv("NOTIFY_CHAT_ID") or 0)
    if not target and len(admins) == 1:
        target = next(iter(admins))
    if target <= 0 or target not in admins:
        raise ValueError("Destinataire privé non configuré")
    return target


def flush(client):
    with closing(database()) as db:
        for _ in range(10):
            with db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT id,message FROM queue ORDER BY id LIMIT 1").fetchone()
                if not row:
                    return
                target = recipient()
                sent = client.call("sendMessage", chat_id=target, text=row[1],
                                   disable_web_page_preview=True)
                if sent["chat"]["type"] != "private" or sent["chat"]["id"] != target:
                    raise ValueError("Envoi privé non confirmé")
                db.execute("DELETE FROM queue WHERE id=?", (row[0],))
                print("Notification privée confirmée", row[1].splitlines()[0])
            time.sleep(1)


if __name__ == "__main__":
    if len(sys.argv) == 2:
        record(*MANUAL[sys.argv[1]], manual=True)
    elif os.getenv("SERVICE_RESULT") in ("timeout", "signal", "core-dump", "oom-kill", "watchdog"):
        record("failed", "Interruption du service de déploiement (" + os.environ["SERVICE_RESULT"] + ").")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from telegram_api import Telegram
    try:
        flush(Telegram(os.environ["BOT_TOKEN"]))
    except Exception as exc:
        print("Alerte conservée pour le prochain passage.", type(exc).__name__)
        sys.exit(1)
