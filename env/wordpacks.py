"""Portable vocabulary only. Never copy a session, log or full cache."""
import json
import re
from pathlib import Path


def unit_file(root, unit):
    if not re.fullmatch(r"B4 Unit\d+ (?:Reading\d+|Text)", unit):
        return None
    return Path(root) / "共享词库" / (unit + ".json")


_BAD_ZH_RE = re.compile(r"[@:/\\\r\n]|\d{5}|https?")


def _is_valid_zh(zh: str) -> bool:
    return bool(
        re.search(r"[一-鿿]", zh)
        and zh not in ("美", "英")
        and "查看详细释义" not in zh
        and len(zh) <= 180
        and not _BAD_ZH_RE.search(zh)
    )


def clean_entry(word, entry):
    if not re.fullmatch(r"[a-z][a-z'-]{0,49}", word) or not isinstance(entry, dict):
        return None
    result = {"meanings": [], "phrases": [], "collocations": []}
    for key, fields in (("meanings", ("pos", "zh")), ("phrases", ("en", "zh"))):
        rows = entry.get(key, [])
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict) or not all(isinstance(row.get(f), str) for f in fields):
                continue
            item = {f: row[f].strip() for f in fields}
            if not _is_valid_zh(item["zh"]):
                continue
            if key == "meanings" and not re.fullmatch(r"[a-z.]{0,10}", item["pos"]):
                continue
            if key == "phrases" and not re.fullmatch(r"[a-zA-Z][a-zA-Z ’'…,./-]{0,120}", item["en"]):
                continue
            if item not in result[key]:
                result[key].append(item)
    pairs = entry.get("collocations", [])
    if isinstance(pairs, list):
        result["collocations"] = sorted({x for x in pairs if isinstance(x, str) and re.fullmatch("[a-z-]{1,48}", x)})
    choices = entry.get("choices", [])
    cleaned_choices = []
    if isinstance(choices, list):
        for row in choices:
            if not isinstance(row, dict) or not isinstance(row.get("ctx"), str) or not isinstance(row.get("zh"), str):
                continue
            ctx = re.sub(r"\s+", " ", row["ctx"].strip())
            zh = row["zh"].strip()
            if not (3 <= len(ctx) <= 300) or "[" not in ctx or "]" not in ctx or _BAD_ZH_RE.search(ctx):
                continue
            if not _is_valid_zh(zh):
                continue
            item = {"ctx": ctx, "zh": zh}
            if item not in cleaned_choices:
                cleaned_choices.append(item)
    if cleaned_choices:
        result["choices"] = cleaned_choices
    return result if result["meanings"] or result["phrases"] or result["collocations"] or cleaned_choices else None


def read_pack(path):
    if not path or not path.is_file():
        return {}
    if path.stat().st_size > 2_000_000:
        raise ValueError("词库文件过大")
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("词库格式不正确")
    return {w: clean for w, entry in raw.items() if (clean := clean_entry(w, entry))}


def merge(target, source):
    for word, entry in source.items():
        dest = target.setdefault(word, {"meanings": [], "phrases": []})
        for key, rows in entry.items():
            for row in rows:
                if row not in dest.setdefault(key, []):
                    dest[key].append(row)


def _write_pack(path, pack):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(pack, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf8")
    tmp.replace(path)


def export_words(path, cache, words):
    if not path:
        return
    pack = read_pack(path)
    for word in words:
        word = word.strip().lower()
        item = clean_entry(word, cache.get(word))
        if item:
            merge(pack, {word: item})
    if pack:
        _write_pack(path, pack)


def load_all_packs(root):
    packs_dir = Path(root) / "共享词库"
    combined = {}
    file_count = 0
    if not packs_dir.is_dir():
        return combined, 0
    for json_path in sorted(packs_dir.glob("*.json")):
        try:
            pack = read_pack(json_path)
        except (OSError, ValueError):
            continue
        if pack:
            merge(combined, pack)
            file_count += 1
    return combined, file_count


def extract_choices(pack_dict):
    out = {}
    for entry in (pack_dict or {}).values():
        if not isinstance(entry, dict):
            continue
        for row in entry.get("choices", []):
            if not isinstance(row, dict):
                continue
            ctx = row.get("ctx", "").strip()
            zh = row.get("zh", "").strip()
            if not ctx or not zh:
                continue
            bucket = out.setdefault(ctx.lower(), [])
            if zh not in bucket:
                bucket.append(zh)
    return out


def export_choice(path, word, ctx, zh):
    if not path or not word:
        return False
    w = word.strip().lower()
    item = clean_entry(w, {"choices": [{"ctx": ctx, "zh": zh}]})
    if not item:
        return False
    pack = read_pack(path)
    merge(pack, {w: item})
    _write_pack(path, pack)
    return True


def remove_choice(path, word, ctx, zh):
    if not path or not path.is_file() or not word:
        return False
    w = word.strip().lower()
    norm_ctx = re.sub(r"\s+", " ", str(ctx or "").strip()).lower()
    norm_zh = str(zh or "").strip()
    if not norm_ctx or not norm_zh:
        return False
    pack = read_pack(path)
    entry = pack.get(w)
    if not isinstance(entry, dict) or "choices" not in entry:
        return False
    kept = [
        row for row in entry["choices"]
        if not (str(row.get("ctx", "")).strip().lower() == norm_ctx and str(row.get("zh", "")).strip() == norm_zh)
    ]
    if len(kept) == len(entry["choices"]):
        return False
    if kept:
        entry["choices"] = kept
    else:
        entry.pop("choices", None)
    _write_pack(path, pack)
    return True
