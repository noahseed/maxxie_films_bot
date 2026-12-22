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
from urllib.request import urlopen

REPO = "noahseed/maxxie_films_bot"
BASE = Path(__file__).resolve().parent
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


def approved(sha):
    runs = api("actions/workflows/tests.yml/runs?branch=main&event=push&head_sha=" + sha)["workflow_runs"]
    if not runs:
        return False
    run = max(runs, key=lambda r: r["id"])
    if not (run["head_sha"] == sha and run["head_branch"] == "main" and
            run["event"] == "push" and run["status"] == "completed" and
            run["conclusion"] == "success" and run["head_repository"]["full_name"] == REPO):
        return False
    data = api(f"actions/runs/{run['id']}/jobs?per_page=100")
    jobs = data["jobs"]
    return (len(jobs) == data["total_count"] == 4 and {j["name"] for j in jobs} == JOBS and
            all(j["head_sha"] == sha and j["run_attempt"] == run["run_attempt"] and
                j["status"] == "completed" and j["conclusion"] == "success" and
                any(s["name"] == STEP and s["conclusion"] == "success" for s in j["steps"])
                for j in jobs))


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
            raise ValueError("Contrôle à revalider manuellement : " + name)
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
        raise ValueError(f"Modules utilisés par root à valider manuellement : {sorted(protected)}")
    if changed:
        with tempfile.TemporaryDirectory(dir=STATE) as backup:
            for name in changed:
                shutil.copyfile(APP / name, Path(backup) / name)
            try:
                for name in changed:
                    replace(folder / name, APP / name)
                restart()
            except Exception:
                for name in changed:
                    replace(Path(backup) / name, APP / name)
                restart()
                raise
    tmp = STATE / "current.tmp"
    tmp.write_text(sha)
    tmp.replace(STATE / "current")
    print(f"Version validée {sha}, modules mis à jour : {len(changed)}")


def main():
    with open("/run/maxxie-films-deploy.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        sha = head()
        current = STATE / "current"
        if current.exists() and current.read_text() == sha:
            return
        if not approved(sha):
            print("En attente des quatre validations GitHub pour", sha)
            return
        with tempfile.TemporaryDirectory(dir="/run") as tmp:
            folder = Path(tmp)
            prepare(sha, folder)
            if approved(sha) and head() == sha:
                deploy(sha, folder)
            else:
                print("Validation ou branche modifiée, publication annulée.")


if __name__ == "__main__":
    main()
