"""Apple Notes integration.

Apple Notes has no public API and AppleScript silently strips checklist
state from note bodies. So we use two narrow paths:

- WRITE checklist items: a user-installed Shortcuts shortcut named in
  config (e.g. `MovieNightAppend`) that appends a single line as a native
  interactive checklist item to a named note. We invoke it via
  `shortcuts run`, one call per item. This preserves iCloud sharing and
  the existing checkbox state of items already in the note.

- READ checklist state: parse the Notes SQLite store directly. See
  `notes_db.read_checklist`.
"""

import shutil
import subprocess


def _escape(s):
    return s.replace("\\", "\\\\").replace('"', '\\"')


def find_or_create(title):
    """Idempotently ensure a note with this title exists."""
    script = f'''
    tell application "Notes"
        if not (exists note "{_escape(title)}") then
            make new note with properties {{name:"{_escape(title)}", body:"<h1>{_escape(title)}</h1>"}}
        end if
    end tell
    '''
    subprocess.run(["osascript", "-e", script], check=True, capture_output=True)


def append_checklist_item(shortcut_name, text):
    """Append `text` as a native checklist item via the user's shortcut.

    Requires the user to have created a Shortcuts shortcut that:
      - accepts Text as Shortcut Input
      - performs `Append Checklist Item [Shortcut Input] to [<note>]`

    Uses `--input-path -` to pass the text via stdin. The `-i text` form
    of `shortcuts run` resolves the value as a file path first, which
    fails on any text containing a slash (e.g. "4/5").
    """
    if shutil.which("shortcuts") is None:
        raise RuntimeError("`shortcuts` CLI not found (needs macOS)")
    proc = subprocess.run(
        ["shortcuts", "run", shortcut_name, "--input-path", "-"],
        input=text,
        capture_output=True,
        text=True,
        timeout=20,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"shortcut {shortcut_name!r} failed (exit {proc.returncode}): "
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
