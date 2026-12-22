"""Synchroniser le code du bot avec la dernière version validée de main."""
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import sys
from urllib.request import urlopen

REPO = "noahseed/maxxie_films_bot"
BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
import alerts

APP = Path("/opt/maxxie-films-bot")
STATE = Path("/var/lib/maxxie-films-deploy")
SERVICE = "maxxie-films-bot.service"
MODULES = """backups bot catalogue catalogue_features catalogue_ui database
enrich_catalogue migrate_postgres monitor openai_api posters reconcile_catalogue
search telegram_api thumbnails""".split()
FILES = {name + ".py" for name in MODULES}
POLICY = {".github/workflows/tests.yml": "tests.yml", "tests/run_postgres.py": "run_postgres.py"}
JOBS = {"Python 3.11 / sqlite", "Python 3.13 / sqlite",
        "Python 3.14 / sqlite", "Python 3.13 / postgres"}
STEP = "Tests du bot, des miniatures et des migrations"


def api(path):
    with urlopen(f"https://api.github.com/repos/{REPO}/{path}", timeout=25) as response:
        return json.load(response)


def head():
    sha = api("commits/main")["sha"]
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Commit invalide")
    return sha


class Blocked(Exception):
    pass


class DeploymentFailed(Exception):
    pass


def approved(sha, event):
    runs = api("actions/workflows/tests.yml/runs?branch=main&event=push&head_sha=" + sha)["workflow_runs"]
    if not runs:
        return False
    run = max(runs, key=lambda r: r["id"])
    event["run"] = f"{int(run['id'])}/{int(run['run_attempt'])}"
    if run["status"] != "completed":
        return False
    if not (run["head_sha"] == sha and run["head_branch"] == "main" and
            run["event"] == "push" and run["head_repository"]["full_name"] == REPO):
        raise Blocked("La validation GitHub ne correspond pas au commit de main.")
    if run["conclusion"] != "success":
        reasons = {"failure": "Échec des contrôles GitHub Actions.",
                   "cancelled": "Exécution GitHub Actions annulée.",
                   "timed_out": "Délai dépassé sur GitHub Actions.",
                   "skipped": "Contrôles GitHub Actions ignorés."}
        reason = reasons.get(run["conclusion"], "Validation GitHub Actions refusée.")
        if run["conclusion"] == "failure":
            try:
                jobs = api(f"actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
                failed = sorted(j["name"] for j in jobs if j["name"] in JOBS and j["conclusion"] != "success")
                if failed:
                    reason += " " + ", ".join(failed)
            except (OSError, KeyError, ValueError):
                pass
        raise Blocked(reason)
    data = api(f"actions/runs/{run['id']}/jobs?per_page=100")
    jobs = data["jobs"]
    if len(jobs) != 4 or data["total_count"] != 4 or {j["name"] for j in jobs} != JOBS:
        raise Blocked("Les quatre environnements GitHub requis ne sont pas tous validés.")
    for j in jobs:
        if not (j["head_sha"] == sha and j["run_attempt"] == run["run_attempt"] and
                j["status"] == "completed" and j["conclusion"] == "success" and
                any(s["name"] == STEP and s["conclusion"] == "success" for s in j["steps"])):
            raise Blocked("Tests absents ou non validés sur " + j["name"] + ".")
    return True


def prepare(sha, folder):
    # Aucun lien ni script d'installation de l'archive n'est extrait.
    prefix = f"maxxie_films_bot-{sha}/"
    with urlopen(f"https://codeload.github.com/{REPO}/tar.gz/{sha}", timeout=45) as stream:
        with tarfile.open(fileobj=stream, mode="r|gz") as archive:
            for member in archive:
                if not member.name.startswith(prefix):
                    continue
                name = member.name[len(prefix):]
                if name not in FILES | POLICY.keys() and not re.fullmatch(r"tests/test_\w+\.py", name):
                    continue
                if not member.isfile() or member.size > 4_000_000:
                    raise ValueError(name)
                path = folder / name
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as output:
                    shutil.copyfileobj(archive.extractfile(member), output)
    for name in FILES:
        if not (folder / name).is_file():
            raise ValueError(name)
    for name, reference in POLICY.items():
        if (folder / name).read_bytes() != (BASE / reference).read_bytes():
            raise Blocked("Contrôle à revalider manuellement : " + name)
    folder.chmod(0o755)
    subprocess.run(["systemd-run", "--quiet", "--wait", "--pipe", "--collect",
                    "--working-directory=" + str(folder), "-p", "User=nobody",
                    "-p", "InaccessiblePaths=-/run/postgresql", "-p", "PrivateTmp=yes",
                    "-p", "PrivateNetwork=yes", "-p", "ProtectHome=yes", "-p", "ProtectSystem=strict",
                    "-p", "NoNewPrivileges=yes", "-p", "Nice=15", "-p", "RuntimeMaxSec=10min",
                    "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "LANG=C.UTF-8", "HOME=/tmp",
                    "/bin/sh", str(BASE / "check.sh")], check=True)


def replace(source, target):
    with tempfile.NamedTemporaryFile(dir=APP, delete=False) as out:
        out.write(source.read_bytes())
        os.fchmod(out.fileno(), 0o644)
    os.replace(out.name, target)


def restart():
    subprocess.run(["systemctl", "restart", SERVICE], check=True)
    time.sleep(10)
    subprocess.run(["systemctl", "is-active", "--quiet", SERVICE], check=True)


def deploy(sha, folder):
    changed = [name for name in FILES if (folder / name).read_bytes() != (APP / name).read_bytes()]
    protected = {"backups.py", "monitor.py", "telegram_api.py"}.intersection(changed)
    if protected:
        raise Blocked(f"Modules utilisés par root à valider manuellement : {sorted(protected)}")
    if changed:
        with tempfile.TemporaryDirectory(dir=STATE) as backup:
            for name in changed:
                shutil.copyfile(APP / name, Path(backup) / name)
            try:
                for name in changed:
                    replace(folder / name, APP / name)
                restart()
            except Exception as exc:
                cause = "Redémarrage du bot impossible" if isinstance(exc, subprocess.CalledProcessError) else "Échec de copie du code"
                try:
                    for name in changed:
                        replace(Path(backup) / name, APP / name)
                    restart()
                except Exception as rollback:
                    raise DeploymentFailed(cause + ". Restauration non confirmée, vérifier le bot.") from rollback
                raise DeploymentFailed(cause + ". Code précédent restauré et bot actif.") from exc
    tmp = STATE / "current.tmp"
    tmp.write_text(sha)
    tmp.replace(STATE / "current")
    print(f"Version validée {sha}, modules mis à jour : {len(changed)}")
    return len(changed)


def check(event):
    event["phase"] = "lecture de main sur GitHub"
    sha = event["sha"] = head()
    current = STATE / "current"
    if current.exists() and current.read_text() == sha:
        return
    event["phase"] = "vérification de GitHub Actions"
    if not approved(sha, event):
        print("En attente des quatre validations GitHub pour", sha)
        return
    with tempfile.TemporaryDirectory(dir="/run") as tmp:
        folder = Path(tmp)
        event["phase"] = "récupération ou vérification de l’archive"
        try:
            prepare(sha, folder)
        except subprocess.CalledProcessError as exc:
            backend = {41: "SQLite", 42: "PostgreSQL"}.get(exc.returncode)
            if backend:
                raise Blocked(f"Suite {backend} du VPS en échec, ignorée ou incomplète.") from exc
            raise Blocked("Impossible de terminer le contrôle isolé du VPS.") from exc
        event["phase"] = "contrôle final sur GitHub"
        if not approved(sha, event):
            raise Blocked("La validation GitHub a changé pendant les tests.")
        if head() != sha:
            raise Blocked("Un commit plus récent a remplacé cette version.")
        event["phase"] = "installation sur le VPS"
        count = deploy(sha, folder)
    return (f"{count} module(s) mis à jour. Bot redémarré et actif." if count
            else "Version validée. Code du bot déjà à jour, sans redémarrage.")


def main():
    event = {"phase": "verrouillage du déploiement"}
    try:
        with open("/run/maxxie-films-deploy.lock", "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return  # Un autre passage traite déjà la version.
            reason = check(event)
    except Blocked as exc:
        print("Publication bloquée", exc)
        alerts.record("blocked", str(exc), event.get("sha", ""), event.get("run", ""))
    except Exception as exc:
        reason = str(exc) if isinstance(exc, DeploymentFailed) else (
            f"Erreur pendant la phase de {event['phase']} ({type(exc).__name__}).")
        alerts.record("failed", reason, event.get("sha", ""), event.get("run", ""))
        raise
    else:
        if reason:
            alerts.record("ok", reason, event["sha"], event["run"])


if __name__ == "__main__":
    main()
