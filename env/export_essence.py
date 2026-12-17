"""Export clean pre-exam study notes (Markdown + Anki TSV) from 共享词库/*.json."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import re
import sys
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

import wordpacks


def _natural_unit_key(name: str) -> tuple[Any, ...]:
    parts = re.split(r"(\d+)", name.lower())
    return tuple(int(p) if p.isdigit() else p for p in parts)


def _md_escape(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    return cleaned.replace("|", "\\|")


def _tsv_escape(text: str) -> str:
    return re.sub(r"[\t\r\n]+", " ", str(text or "")).strip()


def _format_meanings(meanings: list[dict[str, str]]) -> str:
    items: list[str] = []
    for m in meanings:
        pos = str(m.get("pos", "")).strip()
        zh = str(m.get("zh", "")).strip()
        if not zh:
            continue
        items.append(f"{pos}. {zh}" if pos and not pos.endswith(".") else (f"{pos} {zh}" if pos else zh))
    return "；".join(items)


def _format_phrases(phrases: list[dict[str, str]]) -> str:
    items: list[str] = []
    for p in phrases:
        en = str(p.get("en", "")).strip()
        zh = str(p.get("zh", "")).strip()
        if en and zh:
            items.append(f"`{en}`（{zh}）")
        elif en:
            items.append(f"`{en}`")
    return "；".join(items)


def _format_col_and_phrases(collocations: list[str], phrases: list[dict[str, str]]) -> str:
    parts: list[str] = []
    if collocations:
        parts.append("搭配: " + ", ".join(collocations))
    phr_text = _format_phrases(phrases)
    if phr_text:
        parts.append("短语: " + phr_text)
    return "<br>".join(parts) if parts else "-"


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _load_unit_records(src_root: Path, unit_filter: str = "") -> tuple[list[tuple[str, dict[str, Any]]], list[dict[str, Any]]]:
    packs_dir = Path(src_root) / "共享词库"
    if not packs_dir.is_dir():
        raise ValueError("未找到 共享词库 目录")

    needle = unit_filter.strip().lower()
    units: list[tuple[str, dict[str, Any]]] = []
    for json_path in sorted(packs_dir.glob("*.json"), key=lambda p: _natural_unit_key(p.stem)):
        if needle and needle not in json_path.stem.lower():
            continue
        try:
            pack = wordpacks.read_pack(json_path)
        except (OSError, ValueError):
            continue
        if pack:
            units.append((json_path.stem, pack))

    if not units:
        raise ValueError("共享词库 中没有可导出的有效单元词库")

    records: list[dict[str, Any]] = []
    for unit_name, pack in units:
        for word in sorted(pack.keys()):
            entry = pack[word]
            meanings = entry.get("meanings", [])
            phrases = entry.get("phrases", [])
            collocations = entry.get("collocations", [])
            choices = entry.get("choices", [])
            pos_counts = Counter(m.get("pos", "").strip() for m in meanings if m.get("pos", "").strip())
            records.append({
                "unit": unit_name,
                "word": word,
                "meanings": meanings,
                "phrases": phrases,
                "collocations": collocations,
                "choices": choices,
                "is_multi_pos": len(pos_counts) >= 2,
                "is_same_pos_poly": any(c >= 2 for c in pos_counts.values()),
            })
    return units, records


def _build_essence_md(units: list[tuple[str, dict[str, Any]]], records: list[dict[str, Any]]) -> str:
    unique_words = {r["word"] for r in records}
    multi_pos_rows = [r for r in records if r["is_multi_pos"]]
    same_pos_rows = [r for r in records if r["is_same_pos_poly"]]
    total_cols = sum(len(r["collocations"]) for r in records)
    total_phrs = sum(len(r["phrases"]) for r in records)
    choice_rows = [(r["word"], r["unit"], c["ctx"], c["zh"]) for r in records for c in r["choices"]]

    lines = [
        "# 高频易混与多义词考前精华",
        "",
        "| 指标 | 数值 |",
        "| --- | ---: |",
        f"| 覆盖单元 | {len(units)} 个 |",
        f"| 词条总数 / 去重词数 | {len(records)} / {len(unique_words)} |",
        f"| 跨词性易混词 | {len(multi_pos_rows)} |",
        f"| 同词性多义词 | {len(same_pos_rows)} |",
        f"| 核心搭配条数 | {total_cols} |",
        f"| 固定短语条数 | {total_phrs} |",
        f"| 已核实语境原句 | {len(choice_rows)} |",
        "",
        "## 一、跨词性易混词（动 / 名 / 形兼类坑）",
        "",
    ]

    if multi_pos_rows:
        lines.extend([
            "| 单词 | 单元 | 全部词性与释义 | 核心搭配 / 短语 |",
            "| --- | --- | --- | --- |",
        ])
        for r in multi_pos_rows:
            lines.append(
                f"| **{r['word']}** | {_md_escape(r['unit'])} | "
                f"{_md_escape(_format_meanings(r['meanings']))} | "
                f"{_format_col_and_phrases(r['collocations'], r['phrases']).replace('|', '\\|')} |"
            )
    else:
        lines.append("暂无跨词性词条。")

    lines.extend(["", "## 二、同词性多义词（语境选义高频坑）", ""])
    if same_pos_rows:
        lines.extend([
            "| 单词 | 单元 | 易混释义对照 | 搭配 / 短语 / 核实语境 |",
            "| --- | --- | --- | --- |",
        ])
        for r in same_pos_rows:
            extra = _format_col_and_phrases(r["collocations"], r["phrases"])
            if r["choices"]:
                ctx_notes = [f"{c['ctx']} -> {c['zh']}" for c in r["choices"]]
                extra = (extra + "<br>" if extra != "-" else "") + "语境: " + "；".join(ctx_notes)
            lines.append(
                f"| **{r['word']}** | {_md_escape(r['unit'])} | "
                f"{_md_escape(_format_meanings(r['meanings']))} | "
                f"{extra.replace('|', '\\|')} |"
            )
    else:
        lines.append("暂无同词性多义词条。")

    lines.extend(["", "## 三、核心搭配与固定短语速查（按单元）", ""])
    for unit_name, _pack in units:
        unit_items = [r for r in records if r["unit"] == unit_name and (r["collocations"] or r["phrases"])]
        if not unit_items:
            continue
        lines.append(f"### {unit_name}")
        lines.append("")
        for r in unit_items:
            segs: list[str] = []
            if r["collocations"]:
                segs.append("搭配: `" + "` / `".join(r["collocations"]) + "`")
            if r["phrases"]:
                phr_items = [f"`{p['en']}`（{p['zh']}）" for p in r["phrases"]]
                segs.append("短语: " + "；".join(phr_items))
            lines.append(f"- **{r['word']}**：{'；'.join(segs)}")
        lines.append("")

    if choice_rows:
        lines.extend([
            "## 四、已核实语境原句对照",
            "",
            "| 单词 | 单元 | 原句 | 正确释义 |",
            "| --- | --- | --- | --- |",
        ])
        for word, unit_name, ctx, zh in choice_rows:
            lines.append(
                f"| **{word}** | {_md_escape(unit_name)} | {_md_escape(ctx)} | {_md_escape(zh)} |"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _build_all_units_md(units: list[tuple[str, dict[str, Any]]], records: list[dict[str, Any]]) -> str:
    lines = ["# 全单元词汇与短语总表", "", "## 目录", ""]
    for unit_name, pack in units:
        anchor = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "-", f"{unit_name}（{len(pack)} 词）".lower()).strip("-")
        lines.append(f"- [{unit_name}（{len(pack)} 词）](#{anchor})")
    lines.append("")

    for unit_name, pack in units:
        lines.extend([
            f"## {unit_name}（{len(pack)} 词）",
            "",
            "| 单词 | 标记 | 释义 | 搭配与短语 |",
            "| --- | --- | --- | --- |",
        ])
        for r in [rec for rec in records if rec["unit"] == unit_name]:
            tags: list[str] = []
            if r["is_multi_pos"]:
                tags.append("跨词性")
            if r["is_same_pos_poly"]:
                tags.append("多义")
            tag_str = " / ".join(tags) if tags else "-"
            extra = _format_col_and_phrases(r["collocations"], r["phrases"])
            if r["choices"]:
                ctx_notes = [f"{c['ctx']} -> {c['zh']}" for c in r["choices"]]
                extra = (extra + "<br>" if extra != "-" else "") + "语境: " + "；".join(ctx_notes)
            lines.append(
                f"| **{r['word']}** | {tag_str} | "
                f"{_md_escape(_format_meanings(r['meanings']))} | "
                f"{extra.replace('|', '\\|')} |"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _build_anki_tsv(records: list[dict[str, Any]]) -> str:
    lines = [
        "#separator:tab",
        "#html:false",
        "#tags column:3",
    ]
    for r in records:
        hints: list[str] = []
        tags = [re.sub(r"\s+", "_", r["unit"])]
        if r["is_multi_pos"]:
            hints.append("跨词性")
            tags.append("multi_pos")
        if r["is_same_pos_poly"]:
            hints.append("多义")
            tags.append("polysemy")
        if r["collocations"]:
            tags.append("has_collocation")
        hint_str = f" ({'/'.join(hints)})" if hints else ""
        front = _tsv_escape(f"{r['word']}{hint_str} [{r['unit']}]")

        back_parts: list[str] = []
        m_text = _format_meanings(r["meanings"])
        if m_text:
            back_parts.append(m_text)
        if r["collocations"]:
            back_parts.append("搭配: " + ", ".join(r["collocations"]))
        if r["phrases"]:
            back_parts.append("短语: " + "；".join(f"{p['en']} ({p['zh']})" for p in r["phrases"]))
        if r["choices"]:
            back_parts.append("语境: " + "；".join(f"{c['ctx']} -> {c['zh']}" for c in r["choices"]))
        back = _tsv_escape(" | ".join(back_parts))
        lines.append(f"{front}\t{back}\t{' '.join(tags)}")
    return "\n".join(lines) + "\n"


def build_essence_outputs(
    src_root: Path | str,
    out_dir: Optional[Path | str] = None,
    unit_filter: str = "",
) -> dict[str, Any]:
    """Generate Markdown study notes and Anki TSV into out_dir (default: src_root/考前精华)."""
    src_root = Path(src_root).resolve()
    target_dir = Path(out_dir).resolve() if out_dir else (src_root / "考前精华")

    units, records = _load_unit_records(src_root, unit_filter=unit_filter)
    essence_path = target_dir / "高频易混与多义词精华.md"
    all_units_path = target_dir / "全单元词汇与短语总表.md"
    anki_path = target_dir / "Anki词卡.tsv"

    _write_text_atomic(essence_path, _build_essence_md(units, records))
    _write_text_atomic(all_units_path, _build_all_units_md(units, records))
    _write_text_atomic(anki_path, _build_anki_tsv(records))

    return {
        "units": len(units),
        "total_entries": len(records),
        "unique_words": len({r["word"] for r in records}),
        "multi_pos": sum(1 for r in records if r["is_multi_pos"]),
        "same_pos_poly": sum(1 for r in records if r["is_same_pos_poly"]),
        "collocations": sum(len(r["collocations"]) for r in records),
        "phrases": sum(len(r["phrases"]) for r in records),
        "choices": sum(len(r["choices"]) for r in records),
        "files": [essence_path, all_units_path, anki_path],
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="从 共享词库/*.json 提取考前精华笔记与 Anki 词卡")
    parser.add_argument("--unit", default="", help="仅导出名称包含该关键字的单元（如 Unit6）")
    parser.add_argument("--out", default="", help="输出目录（默认项目根目录下的 考前精华/）")
    args = parser.parse_args(argv)

    here = Path(__file__).resolve().parent
    src_root = here.parent if here.name.lower() == "env" else here
    stats = build_essence_outputs(src_root, out_dir=args.out or None, unit_filter=args.unit)
    print(
        f"[精华提取完成] 共处理 {stats['units']} 个单元 / {stats['total_entries']} 条词条"
        f"（去重 {stats['unique_words']} 词 | 跨词性 {stats['multi_pos']} | 同词性多义 {stats['same_pos_poly']}"
        f" | 搭配 {stats['collocations']} | 短语 {stats['phrases']} | 核实语境 {stats['choices']}）"
    )
    for path in stats["files"]:
        print(f"  - {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
