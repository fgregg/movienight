"""Thin wrapper around the macOS `security` CLI for storing per-service passwords.

Stored under service name `movienight-<svc>` so we don't collide with anything
else the user has."""

import subprocess


def _service(svc):
    return f"movienight-{svc}"


def store(svc, account, password):
    """Store (or update) a password for an account under a movienight service."""
    subprocess.run(
        [
            "security",
            "add-generic-password",
            "-a", account,
            "-s", _service(svc),
            "-w", password,
            "-U",  # update if exists
        ],
        check=True,
        capture_output=True,
    )


def fetch(svc, account):
    """Return the stored password, or None if not set."""
    proc = subprocess.run(
        [
            "security",
            "find-generic-password",
            "-a", account,
            "-s", _service(svc),
            "-w",
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def delete(svc, account):
    """Remove the stored password. No-op if missing."""
    subprocess.run(
        [
            "security",
            "delete-generic-password",
            "-a", account,
            "-s", _service(svc),
        ],
        capture_output=True,
    )
