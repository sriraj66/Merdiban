"""Read the tables of a MySQL dump (.sql from mysqldump / MySqlBackup.NET) without a MySQL server.

    tables = read_dump(path_or_text)          # {"customer": [{"code": "C001", "name": ...}, ...], ...}

Understands CREATE TABLE (for the column order when an INSERT has no column list), INSERT [IGNORE] INTO with one
or many rows, 'single' / "double" quoted strings with backslash escapes and doubled quotes, NULL, numbers,
_binary / _utf8 prefixes, comments, and USE `db` lines (only the first database is read unless ``database`` is
given). Values come back as str (numbers too, so money keeps its exact digits) or None for NULL.
"""
from __future__ import annotations

import re
from pathlib import Path

ESCAPES = {"0": "\0", "b": "\b", "n": "\n", "r": "\r", "t": "\t", "Z": "\x1a", "\\": "\\", "'": "'", '"': '"'}


def _statements(text: str):
    """Split SQL text into statements on ';' outside quotes and comments."""
    buf, i, n = [], 0, len(text)
    quote = None
    start = 0
    while i < n:
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                if i + 1 < n and text[i + 1] == quote:  # doubled quote
                    i += 2
                    continue
                quote = None
        else:
            if ch in ("'", '"', "`"):
                quote = ch
            elif ch == "-" and text.startswith("-- ", i) or ch == "#":
                j = text.find("\n", i)
                j = n if j < 0 else j
                buf.append(text[start:i])
                start = i = j
                continue
            elif ch == "/" and text.startswith("/*", i):
                j = text.find("*/", i + 2)
                j = n if j < 0 else j + 2
                buf.append(text[start:i])
                start = i = j
                continue
            elif ch == ";":
                buf.append(text[start:i])
                yield "".join(buf).strip()
                buf, start = [], i + 1
        i += 1
    buf.append(text[start:])
    last = "".join(buf).strip()
    if last:
        yield last


def _values(s: str, pos: int):
    """Parse ( ... ),( ... ) row tuples starting at pos. Yields lists of values."""
    n = len(s)
    while pos < n:
        while pos < n and s[pos] in " \t\r\n,":
            pos += 1
        if pos >= n or s[pos] != "(":
            return
        pos += 1
        row = []
        while True:
            while s[pos] in " \t\r\n":
                pos += 1
            ch = s[pos]
            if ch in ("'", '"'):
                q, pos, out = ch, pos + 1, []
                while True:
                    c = s[pos]
                    if c == "\\":
                        out.append(ESCAPES.get(s[pos + 1], s[pos + 1]))
                        pos += 2
                    elif c == q:
                        if pos + 1 < n and s[pos + 1] == q:
                            out.append(q)
                            pos += 2
                        else:
                            pos += 1
                            break
                    else:
                        out.append(c)
                        pos += 1
                row.append("".join(out))
            else:
                m = re.compile(r"[^,)]*").match(s, pos)
                tok = m.group(0).strip()
                pos = m.end()
                if tok.upper() == "NULL":
                    row.append(None)
                elif tok.lower().startswith(("_binary", "_utf8", "_latin1")) or tok.lower().startswith("x'"):
                    row.append(tok.split("'")[1] if "'" in tok else tok)
                else:
                    row.append(tok)
            while s[pos] in " \t\r\n":
                pos += 1
            if s[pos] == ",":
                pos += 1
                continue
            if s[pos] == ")":
                pos += 1
                break
            raise ValueError(f"bad value list near: {s[max(0, pos - 40):pos + 40]!r}")
        yield row


def _top_level_split(body: str) -> list[str]:
    """Column definitions of CREATE TABLE: split on commas outside parentheses and quotes."""
    parts, depth, quote, cur = [], 0, None, []
    for ch in body:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "'\"`":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
            continue
        cur.append(ch)
    parts.append("".join(cur))
    return parts


CREATE_RE = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?`?(\w+)`?\s*\((.*)\)", re.I | re.S)
INSERT_RE = re.compile(r"(?:INSERT|REPLACE)\s+(?:IGNORE\s+)?INTO\s+`?(\w+)`?\s*(\(([^)]*)\))?\s*VALUES\s*", re.I)
USE_RE = re.compile(r"USE\s+`?([\w$]+)`?", re.I)


def read_dump(source, database: str | None = None, tables: set | None = None) -> dict[str, list[dict]]:
    """``source``: a path or the SQL text. ``tables``: only these (lower-case names)."""
    text = Path(source).read_text(encoding="utf-8", errors="replace") if isinstance(source, Path) or (
        isinstance(source, str) and "\n" not in source and Path(source).exists()) else source
    columns: dict[str, list[str]] = {}
    out: dict[str, list[dict]] = {}
    current_db = None
    for stmt in _statements(text):
        head = stmt[:30].upper()
        if head.startswith("USE "):
            m = USE_RE.match(stmt)
            name = m.group(1) if m else None
            if current_db is not None and database is None:
                break  # dump of several databases: read the first one only
            current_db = name
            continue
        if database and current_db and current_db.lower() != database.lower():
            continue
        if head.startswith("CREATE TABLE"):
            m = CREATE_RE.match(stmt)
            if m:
                cols = []
                for line in _top_level_split(m.group(2)):
                    line = line.strip()
                    cm = re.match(r"`(\w+)`", line) or re.match(r"(\w+)\s", line)
                    if cm and not re.match(r"(PRIMARY|UNIQUE|KEY|INDEX|CONSTRAINT|FULLTEXT)\b", line, re.I):
                        cols.append(cm.group(1).lower())
                columns[m.group(1).lower()] = cols
            continue
        m = INSERT_RE.match(stmt)
        if not m:
            continue
        table = m.group(1).lower()
        if tables and table not in tables:
            continue
        cols = ([c.strip(" `").lower() for c in m.group(3).split(",")] if m.group(3) else columns.get(table))
        rows = out.setdefault(table, [])
        for vals in _values(stmt, m.end()):
            if cols and len(cols) == len(vals):
                rows.append(dict(zip(cols, vals)))
            else:
                rows.append({f"c{i}": v for i, v in enumerate(vals)})
    return out
