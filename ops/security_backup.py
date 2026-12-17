"""Linux host preflight and encrypted off-host backups for the production Compose project."""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose", "-f", str(ROOT / "docker-compose.prod.yml")]
SITES = "/home/frappe/frappe-bench/sites"
MOUNTS = {
    "mariadb": ["/var/lib/mysql"],
    "frappe-web": [SITES, "/home/frappe/frappe-bench/logs"],
    "redis-cache": ["/data"],
    "redis-queue": ["/data"],
}


def run(*cmd):
    return subprocess.run(cmd, cwd=ROOT, text=True, capture_output=True, check=True).stdout.strip()


def encrypted(path):
    device = run("findmnt", "-n", "-o", "SOURCE", "--target", str(path)).partition("[")[0]
    if not device.startswith("/dev/"):
        return False
    devices = json.loads(run("lsblk", "--inverse", "--json", "-o", "NAME,TYPE", device))

    def protected(node):
        parents = node.get("children", [])
        return node["type"] == "crypt" or (bool(parents) and all(map(protected, parents)))

    roots = devices["blockdevices"]
    return bool(roots) and all(map(protected, roots))


def preflight():
    failed = []
    sites = None
    for service, targets in MOUNTS.items():
        container = run(*COMPOSE, "ps", "-q", service)
        if not container:
            raise RuntimeError(f"{service} is offline")
        entries = json.loads(run("docker", "inspect", "--format", "{{json .Mounts}}", container))
        mounts = {row["Destination"]: Path(row["Source"]) for row in entries}
        for target in targets:
            path = mounts.get(target)
            ok = bool(path and path.is_dir() and encrypted(path))
            print(service, target, "dm-crypt" if ok else "unverified", flush=True)
            if not ok:
                failed.append(target)
            if target == SITES:
                sites = path
    if failed:
        raise RuntimeError("Unverified storage. Backup staging refused.")
    return sites


def digest(path):
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def validate_export(stage):
    files = list(stage.iterdir())
    parts = (r"database(?:-enc)?\.sql\.gz", r"files(?:-enc)?\.tar(?:\.gz)?",
             r"private-files(?:-enc)?\.tar(?:\.gz)?", r"site_config_backup(?:-enc)?\.json")
    if len(files) != 4 or any(p.is_symlink() or not p.is_file() or not p.stat().st_size for p in files):
        raise RuntimeError("Incomplete or unexpected bench backup")
    for part in parts:
        if not any(re.fullmatch(r"\d+_\d+-.+?-" + part, p.name) for p in files
                   if not (part.startswith("files") and "-private-files" in p.name)):
            raise RuntimeError("Missing database, configuration or file archive")


def run_backup_with_status(site):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", site):
        raise ValueError("Invalid site")
    status = [*COMPOSE, "exec", "-T", "frappe-web", "bench", "--site", site,
              "execute", "lex.security_monitor.record_backup_result", "--kwargs"]
    try:
        snapshot = backup(site)
    except Exception:
        try:
            run(*status, '{"failed":true}')
        except subprocess.CalledProcessError:
            pass  # The failed service remains visible if ERPNext cannot be reached.
        raise
    run(*status, json.dumps({"snapshot": snapshot}))


def backup(site):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", site):
        raise ValueError("Invalid site")
    if not os.environ.get("RESTIC_REPOSITORY", "").startswith(("sftp:", "s3:https://", "b2:", "azure:", "gs:")):
        raise RuntimeError("Configure a remote restic repository")
    key = Path(os.environ["RESTIC_PASSWORD_FILE"])
    if not key.is_absolute() or not key.is_file() or key.stat().st_mode & 0o077:
        raise RuntimeError("Use a protected absolute restic password file")
    run("restic", "cat", "config")
    sites = preflight()
    parent = sites / site / "private" / "backups"
    if not parent.resolve().is_relative_to(sites.resolve()) or not encrypted(parent.parent):
        raise RuntimeError("Unsafe staging directory")
    parent.mkdir(exist_ok=True)
    if not encrypted(parent):
        raise RuntimeError("Backup path is not on encrypted storage")
    slug = "offsite-" + uuid.uuid4().hex
    stage = parent / slug
    bench = [*COMPOSE, "exec", "-T", "frappe-web", "bench", "--site", site]
    try:
        run(*bench, "backup", "--with-files", "--ignore-backup-conf", "--backup-path",
            f"{SITES}/{site}/private/backups/{slug}")
        if stage.is_symlink() or not stage.is_dir():
            raise RuntimeError("Invalid staging directory")
        validate_export(stage)
        chain = json.loads(run(*bench, "execute", "lex.audit_worm_chain.verify_audit_trail_integrity"))
        if not isinstance(chain.get("verified"), bool):
            raise RuntimeError("Invalid audit verification result")
        (stage / "audit.json").write_text(json.dumps(chain, sort_keys=True))
        expected = {p.name: digest(p) for p in stage.iterdir()}
        lines = run("restic", "backup", "--json", "--tag", "lex-" + site, str(stage)).splitlines()
        snapshot = next(row["snapshot_id"] for row in map(json.loads, lines) if row.get("message_type") == "summary")
        if not re.fullmatch("[a-f0-9]{8,64}", snapshot):
            raise RuntimeError("No restic snapshot ID")
        run("restic", "check")
        with tempfile.TemporaryDirectory(dir=parent) as target:
            run("restic", "restore", snapshot, "--target", target)
            restored = Path(target) / stage.relative_to("/")
            if {p.name: digest(p) for p in restored.iterdir()} != expected:
                raise RuntimeError("Restored files do not match")
        print(json.dumps(dict(utc=datetime.now(timezone.utc).isoformat(), snapshot=snapshot,
                              archive_recovery="verified", audit_verified=chain["verified"],
                              audit_events=chain["total_events_checked"])))
        if not chain["verified"]:
            raise RuntimeError("Audit mismatch. Snapshot retained for investigation.")
        return snapshot
    finally:
        if stage.is_dir() and not stage.is_symlink():
            shutil.rmtree(stage)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--backup", metavar="SITE")
    args = parser.parse_args()
    try:
        run_backup_with_status(args.backup) if args.backup else preflight()
    except subprocess.CalledProcessError as error:
        # Backup tools can include credentials or data in their diagnostics.
        raise SystemExit(f"{error.cmd[0]} failed with exit status {error.returncode}") from None
