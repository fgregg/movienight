"""Read Apple Notes content directly from the on-disk SQLite store.

AppleScript's `body` of a note returns plain-ish HTML with all checklist
state stripped. The actual structured content (including which checklist
items are checked) lives in `ZICNOTEDATA.ZDATA` as gzipped protobuf.
The `apple-notes-parser` PyPI package ships the protobuf definitions;
we use them directly.
"""

import gzip
import os
import re
import sqlite3
from dataclasses import dataclass

from apple_notes_parser import notestore_pb2

DB_PATH = os.path.expanduser(
    "~/Library/Group Containers/group.com.apple.notes/NoteStore.sqlite"
)

TMDB_ID_RE = re.compile(
    r"(?:\[tmdb:(\d+)\]|themoviedb\.org/movie/(\d+))"
)


@dataclass
class ChecklistLine:
    """One checklist line in a Notes note. Multiple `attribute_run`s with
    the same UUID make up the visual line; we collapse them here."""

    uuid: bytes
    text: str
    done: bool

    @property
    def tmdb_id(self):
        m = TMDB_ID_RE.search(self.text)
        if not m:
            return None
        return int(m.group(1) or m.group(2))


def _find_note_pk(con, title):
    row = con.execute(
        "SELECT Z_PK FROM ZICCLOUDSYNCINGOBJECT WHERE ZTITLE1 = ? LIMIT 1",
        (title,),
    ).fetchone()
    return row[0] if row else None


def _load_blob(con, note_pk):
    row = con.execute(
        "SELECT ZDATA FROM ZICNOTEDATA WHERE ZNOTE = ? LIMIT 1", (note_pk,)
    ).fetchone()
    return gzip.decompress(row[0]) if row else None


def read_checklist(title):
    """Return the checklist lines in the note named `title`. Lines that
    aren't part of a checklist run are skipped."""
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        note_pk = _find_note_pk(con, title)
        if note_pk is None:
            return []
        blob = _load_blob(con, note_pk)
        if blob is None:
            return []
    finally:
        con.close()

    proto = notestore_pb2.NoteStoreProto()
    proto.ParseFromString(blob)
    note = proto.document.note
    text = note.note_text

    # Group consecutive attribute_runs by checklist UUID, joining the text
    # spans into a single line. A new logical line starts when the UUID
    # changes or the run is not a checklist.
    lines = []
    cur_uuid = None
    cur_buf = []
    cur_done = False
    offset = 0
    for run in note.attribute_run:
        chunk = text[offset : offset + run.length]
        offset += run.length
        ps = run.paragraph_style
        is_checklist = ps.HasField("checklist") if ps.IsInitialized() else False
        if is_checklist:
            uuid = ps.checklist.uuid
            done = bool(ps.checklist.done)
            if uuid != cur_uuid:
                if cur_uuid is not None:
                    lines.append(
                        ChecklistLine(cur_uuid, "".join(cur_buf).strip("\n"), cur_done)
                    )
                cur_uuid = uuid
                cur_done = done
                cur_buf = [chunk]
            else:
                cur_buf.append(chunk)
        else:
            if cur_uuid is not None:
                lines.append(
                    ChecklistLine(cur_uuid, "".join(cur_buf).strip("\n"), cur_done)
                )
                cur_uuid = None
                cur_buf = []
                cur_done = False
    if cur_uuid is not None:
        lines.append(
            ChecklistLine(cur_uuid, "".join(cur_buf).strip("\n"), cur_done)
        )
    return lines
