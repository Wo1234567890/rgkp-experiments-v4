"""Resolve references against immutable input text, never model-written quotes."""
import re

def line_table(text):
    return {i: line for i, line in enumerate(text.splitlines(), 1) if line.strip()}

def numbered(text):
    return [{"id": i, "text": line} for i, line in line_table(text).items()]

def resolve(ids, table):
    if (not isinstance(ids, list) or not ids or any(type(i) is not int for i in ids)
            or len(ids) != len(set(ids)) or any(i not in table for i in ids)):
        raise ValueError(f"Invalid reference line IDs: {ids!r}")
    return "\n".join(table[i] for i in sorted(ids))

def evidence_table(content):
    # Retrieval emits original repository line numbers: '123: source'.
    table = {}
    for line in content.splitlines():
        m = re.fullmatch(r"(\d+): (.*)", line)
        if not m:
            raise ValueError("Unexpected repository evidence format")
        i = int(m[1])
        if i in table:
            raise ValueError("Duplicate repository line")
        table[i] = line
    return table

def external_lines(text):
    return [{"id": i, "text": line} for i, line in enumerate(text.splitlines(), 1)]

def external_span(text, span):
    if not isinstance(span, dict) or set(span) != {"start_line", "end_line"}:
        raise ValueError("Invalid external span")
    a,b = span["start_line"],span["end_line"]
    lines = text.splitlines()
    if type(a) is not int or type(b) is not int or not 1 <= a <= b <= len(lines):
        raise ValueError("External span out of range")
    value = "\n".join(lines[a-1:b]).strip()
    if not value or len(value)>500 or len(value.split())>60:
        raise ValueError("External span empty or too long")
    return value
