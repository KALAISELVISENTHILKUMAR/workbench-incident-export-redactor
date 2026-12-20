import base64
import binascii
import csv
import io
import json
import math

MAX_INPUT = 4 * 1024 * 1024

def input_text(payload, *, limit=MAX_INPUT):
    text, files = payload["text"], payload["files"]
    if not isinstance(text, str) or not isinstance(files, list):
        raise ValueError("Provide text or one UTF-8 file.")
    if text.strip() and files or len(files) > 1:
        raise ValueError("Provide either pasted text or one file, not both.")
    if files:
        entry = files[0]
        try:
            encoded = entry["base64"]
            if not isinstance(encoded, str) or len(encoded) > 4 * ((limit + 2) // 3):
                raise ValueError("Input file is too large or invalid.")
            raw = base64.b64decode(encoded, validate=True)
            if len(raw) > limit:
                raise ValueError("Input file is too large.")
            text = raw.decode("utf-8-sig")
        except (KeyError, TypeError, binascii.Error, UnicodeDecodeError):
            raise ValueError("Use a valid UTF-8 file.") from None
    if not text.strip():
        raise ValueError("Input is empty.")
    if len(text.encode("utf-8")) > limit:
        raise ValueError("Input is too large (4 MiB maximum).")
    return text.lstrip("\ufeff")


def parse_json(text, label="input"):
    def strict_object(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("duplicate object key")
            obj[key] = value
        return obj
    def reject_constant(value):
        raise ValueError("non-finite number")
    def finite_float(value):
        out = float(value)
        if not math.isfinite(out):
            raise ValueError("non-finite number")
        return out
    try:
        return json.loads(text, object_pairs_hook=strict_object, parse_constant=reject_constant, parse_float=finite_float)
    except (ValueError, RecursionError):
        raise ValueError(f"Invalid JSON in {label}; use unique keys and finite numbers.") from None


def record_list(data, label, *, max_rows=10000):
    if not isinstance(data, list) or len(data) > max_rows or any(not isinstance(row, dict) for row in data):
        raise ValueError(f"Provide up to {max_rows} objects for {label}.")
    return data


def require_options(payload):
    options = payload["options"]
    if not isinstance(options, dict):
        raise ValueError("Options must be a JSON object.")
    return options


def json_lines(text):
    rows = []
    for line_no, line in enumerate(text.splitlines(), 1):
        if line.strip():
            rows.append(parse_json(line, f"line {line_no}"))
            if len(rows) > 10000:
                raise ValueError("Use at most 10,000 input records.")
    return record_list(rows, "JSONL")


def parse_csv(text):
    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        headers = next(reader, [])
        if not headers or any(not key.strip() for key in headers) or len(set(headers)) != len(headers):
            raise ValueError("CSV needs unique nonempty column names.")
        rows = []
        for line in reader:
            if not line:
                continue
            if len(line) != len(headers):
                raise ValueError(f"CSV row near line {reader.line_num} does not match the header width.")
            rows.append(dict(zip(headers, line)))
            if len(rows) > 10000:
                raise ValueError("Use at most 10,000 CSV rows.")
        return headers, rows
    except csv.Error:
        raise ValueError("Invalid CSV; check field quotes, delimiters, and maximum cell size.") from None

INFO = {
    "title": "Incident Export Redactor",
    "description": "Remove or mask selected fields from local JSON, JSONL, and CSV incident exports.",
    "input_help": "Paste text or upload one UTF-8 JSON, JSONL or CSV file. Options require format and fields (array of field names); optional mode mask/delete and case_sensitive true/false. Inspect your output before sharing: unselected fields are preserved.",
    "source": "https://devpost.com/software/leaklens-q1fev4",
}


def transform(value, match, mode, counts):
    if isinstance(value, dict):
        out = {}
        for key, child in value.items():
            normalized = match(key)
            if normalized in counts:
                counts[normalized] += 1
                if mode == "mask":
                    out[key] = "[REDACTED]"
            else:
                out[key] = transform(child, match, mode, counts)
        return out
    if isinstance(value, list):
        return [transform(value_part, match, mode, counts) for value_part in value]
    return value


def run(payload):
    options = require_options(payload)
    raw = input_text(payload)
    mode, fmt = options.get("mode", "mask"), options.get("format")
    case = options.get("case_sensitive", False)
    names = options.get("fields")
    if (
        fmt not in ("json", "jsonl", "csv") or mode not in ("mask", "delete") or type(case) is not bool or
        not isinstance(names, list) or not 1 <= len(names) <= 100 or
        any(not isinstance(k, str) or not k.strip() or len(k) > 200 for k in names)
    ):
        raise ValueError("Set format (json/jsonl/csv), 1–100 field names, mode (mask/delete), and a boolean case_sensitive value.")
    match = (lambda s: s) if case else str.casefold
    recognized = dict.fromkeys(map(match, names), 0)
    if fmt == "csv":
        headers, rows = parse_csv(raw)
        dropped = [h for h in headers if match(h) in recognized]
        included = [h for h in headers if mode == "mask" or h not in dropped]
        if not included:
            raise ValueError("Delete mode would remove every CSV column; keep one or use mask mode.")
        for header in dropped:
            recognized[match(header)] += len(rows)
        out = io.StringIO(newline="")
        writer = csv.writer(out)
        def spreadsheet_safe(value):
            return "'" + value if value.lstrip(" ").startswith(("=", "+", "-", "@", "\t", "\r", "\n")) else value
        # Retain ordinary values exactly; neutralize formula-like cells in the downloadable CSV.
        writer.writerow([spreadsheet_safe(h) for h in included])
        writer.writerows([("[REDACTED]" if h in dropped else spreadsheet_safe(row[h])) for h in included] for row in rows)
        result, count, media = out.getvalue(), len(rows), "text/csv"
    elif fmt == "jsonl":
        rows = json_lines(raw)
        try:
            result = "".join(json.dumps(transform(row, match, mode, recognized), ensure_ascii=True) + "\n" for row in rows)
        except RecursionError:
            raise ValueError("JSON nesting is too deep.") from None
        count, media = len(rows), "application/x-ndjson"
    else:
        data = parse_json(raw)
        if not isinstance(data, (dict, list)):
            raise ValueError("JSON incident exports must start with an object or array.")
        try:
            result = json.dumps(transform(data, match, mode, recognized), ensure_ascii=True, indent=2) + "\n"
        except RecursionError:
            raise ValueError("JSON nesting is too deep.") from None
        count, media = len(data) if isinstance(data, list) else 1, "application/json"
    return {"summary": {"format": fmt, "mode": mode, "records": count,
                        "fields_changed": {k: v for k, v in recognized.items() if v},
                        "fields_not_found": [k for k, v in recognized.items() if not v],
                        "csv_formula_like_cells_escaped": fmt == "csv",
                        "notice": "Only selected fields were redacted. Review all remaining data before sharing."},
            "artifact": {"name": f"redacted-export.{fmt}", "media_type": media, "text": result}}
