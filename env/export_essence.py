"""Export phone-friendly study notes (A5 portrait PDF + interactive HTML + Anki TSV)."""

from __future__ import annotations

import argparse
from collections import Counter
import html
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

import wordpacks


_BROWSER_CANDIDATES = (
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
)


def _natural_unit_key(name: str) -> tuple[Any, ...]:
    parts = re.split(r"(\d+)", name.lower())
    return tuple(int(p) if p.isdigit() else p for p in parts)


def _tsv_escape(text: str) -> str:
    return re.sub(r"[\t\r\n]+", " ", str(text or "")).strip()


def _format_meanings_plain(meanings: list[dict[str, str]]) -> str:
    items: list[str] = []
    for m in meanings:
        pos = str(m.get("pos", "")).strip()
        zh = str(m.get("zh", "")).strip()
        if not zh:
            continue
        items.append(f"{pos}. {zh}" if pos and not pos.endswith(".") else (f"{pos} {zh}" if pos else zh))
    return "；".join(items)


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


def _render_card_html(r: dict[str, Any], include_unit_pill: bool = True) -> str:
    badges: list[str] = []
    if r["is_multi_pos"]:
        badges.append('<span class="tag tag-pos">跨词性</span>')
    if r["is_same_pos_poly"]:
        badges.append('<span class="tag tag-poly">多义</span>')
    if include_unit_pill:
        badges.append(f'<span class="tag tag-unit">{html.escape(r["unit"])}</span>')

    meaning_lines: list[str] = []
    for m in r["meanings"]:
        pos = str(m.get("pos", "")).strip()
        zh = str(m.get("zh", "")).strip()
        if not zh:
            continue
        pos_tag = pos + ("." if pos and not pos.endswith(".") else "")
        pos_html = f'<span class="pos">{html.escape(pos_tag)}</span> ' if pos_tag else ""
        meaning_lines.append(f'<div class="meaning-row">{pos_html}<span class="zh">{html.escape(zh)}</span></div>')

    col_html = ""
    if r["collocations"]:
        chips = "".join(f'<span class="chip">{html.escape(c)}</span>' for c in r["collocations"])
        col_html = f'<div class="sub-block"><span class="label">搭配</span><div class="chips">{chips}</div></div>'

    phr_html = ""
    if r["phrases"]:
        items = []
        for p in r["phrases"]:
            en = str(p.get("en", "")).strip()
            zh = str(p.get("zh", "")).strip()
            if en and zh:
                items.append(
                    f'<div class="phrase-row"><code>{html.escape(en)}</code> '
                    f'<span class="zh phr-zh">{html.escape(zh)}</span></div>'
                )
            elif en:
                items.append(f'<div class="phrase-row"><code>{html.escape(en)}</code></div>')
        if items:
            phr_html = f'<div class="sub-block"><span class="label">短语</span><div class="phrase-list">{"".join(items)}</div></div>'

    ctx_html = ""
    if r["choices"]:
        ctx_items = [
            f'<div class="phrase-row"><span class="ctx-en">{html.escape(c["ctx"])}</span> '
            f'<span class="zh ctx-zh">→ {html.escape(c["zh"])}</span></div>'
            for c in r["choices"]
        ]
        ctx_html = f'<div class="sub-block"><span class="label">语境</span><div class="phrase-list">{"".join(ctx_items)}</div></div>'

    search_blob = " ".join([
        r["word"],
        r["unit"],
        _format_meanings_plain(r["meanings"]),
        " ".join(r["collocations"]),
        " ".join(f"{p.get('en', '')} {p.get('zh', '')}" for p in r["phrases"]),
        " ".join(f"{c.get('ctx', '')} {c.get('zh', '')}" for c in r["choices"]),
    ]).lower()

    return (
        f'<article class="card" '
        f'data-unit="{html.escape(r["unit"], quote=True)}" '
        f'data-pos="{1 if r["is_multi_pos"] else 0}" '
        f'data-poly="{1 if r["is_same_pos_poly"] else 0}" '
        f'data-col="{1 if r["collocations"] else 0}" '
        f'data-q="{html.escape(search_blob, quote=True)}">'
        f'<div class="card-head">'
        f'<span class="word">{html.escape(r["word"])}</span>'
        f'<div class="tags">{"".join(badges)}</div>'
        f'</div>'
        f'<div class="meanings">{"".join(meaning_lines)}</div>'
        f'{col_html}{phr_html}{ctx_html}'
        f'</article>'
    )


def _build_mobile_html(units: list[tuple[str, dict[str, Any]]], records: list[dict[str, Any]]) -> str:
    unique_words = {r["word"] for r in records}
    focus_records = [r for r in records if r["is_multi_pos"] or r["is_same_pos_poly"]]
    multi_pos_cnt = sum(1 for r in records if r["is_multi_pos"])
    same_pos_cnt = sum(1 for r in records if r["is_same_pos_poly"])
    col_cnt = sum(len(r["collocations"]) for r in records)
    phr_cnt = sum(len(r["phrases"]) for r in records)

    unit_opts = ['<option value="">全部单元</option>']
    for unit_name, pack in units:
        unit_opts.append(
            f'<option value="{html.escape(unit_name, quote=True)}">{html.escape(unit_name)} ({len(pack)})</option>'
        )

    focus_cards = "\n".join(_render_card_html(r, include_unit_pill=True) for r in focus_records)
    if not focus_cards:
        focus_cards = '<p class="empty-note">当前词库暂无跨词性或多义词条目。</p>'

    unit_blocks: list[str] = []
    for unit_name, pack in units:
        unit_recs = [r for r in records if r["unit"] == unit_name]
        cards = "\n".join(_render_card_html(r, include_unit_pill=False) for r in unit_recs)
        unit_blocks.append(
            f'<section class="unit-group" data-unit-group="{html.escape(unit_name, quote=True)}">'
            f'<h2>{html.escape(unit_name)} <span class="unit-cnt">· {len(pack)} 词</span></h2>'
            f'{cards}'
            f'</section>'
        )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>词达人考前精华速记</title>
<style>
  :root {{
    --bg: #f6f7f9;
    --card: #ffffff;
    --ink: #1a1d23;
    --muted: #5a6270;
    --line: #e4e7ec;
    --pos-bg: #eef4ff;
    --pos-ink: #1d4ed8;
    --poly-bg: #fef3c7;
    --poly-ink: #92400e;
    --unit-bg: #f1f3f5;
    --unit-ink: #475569;
  }}
  * {{ box-sizing: border-box; -webkit-tap-highlight-color: transparent; }}
  body {{
    margin: 0;
    background: var(--bg);
    color: var(--ink);
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", "Segoe UI", sans-serif;
    font-size: 16px;
    line-height: 1.55;
  }}
  .wrap {{ max-width: 680px; margin: 0 auto; padding: 12px 12px 40px; }}
  header.doc-title {{
    background: var(--card);
    border: 1px solid var(--line);
    border-radius: 12px;
    padding: 14px 16px;
    margin-bottom: 10px;
  }}
  header.doc-title h1 {{ margin: 0 0 6px; font-size: 20px; font-weight: 700; }}
  .stats {{ font-size: 13px; color: var(--muted); }}
  .toolbar {{
    position: sticky;
    top: 0;
    z-index: 20;
    background: rgba(246, 247, 249, 0.96);
    backdrop-filter: blur(8px);
    padding: 8px 0 10px;
    border-bottom: 1px solid var(--line);
    margin-bottom: 12px;
  }}
  .controls-row {{ display: flex; gap: 8px; margin-bottom: 8px; }}
  select, input[type="search"] {{
    flex: 1;
    min-width: 0;
    height: 38px;
    padding: 0 10px;
    border: 1px solid #d0d5dd;
    border-radius: 8px;
    background: #fff;
    font-size: 15px;
    color: var(--ink);
  }}
  .pills {{ display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }}
  .pill {{
    border: 1px solid #d0d5dd;
    background: #fff;
    color: var(--ink);
    border-radius: 999px;
    padding: 5px 11px;
    font-size: 13px;
    cursor: pointer;
  }}
  .pill.active {{ background: #1a1d23; color: #fff; border-color: #1a1d23; }}
  .pill.quiz-on {{ background: #b45309; color: #fff; border-color: #b45309; }}
  .quiz-tip {{ font-size: 12px; color: #92400e; margin-top: 6px; display: none; }}
  body.quiz-mode .quiz-tip {{ display: block; }}
  .sec-title {{
    margin: 16px 2px 10px;
    font-size: 17px;
    font-weight: 700;
    color: var(--ink);
    border-left: 4px solid #1d4ed8;
    padding-left: 8px;
  }}
  .unit-group h2 {{
    margin: 18px 2px 8px;
    font-size: 15px;
    font-weight: 700;
    color: #334155;
    padding-bottom: 4px;
    border-bottom: 1px solid var(--line);
  }}
  .unit-cnt {{ font-weight: 400; color: var(--muted); font-size: 13px; }}
  .card {{
    background: var(--card);
    border: 1px solid var(--line);
    border-radius: 10px;
    padding: 12px 14px;
    margin-bottom: 10px;
  }}
  .card-head {{
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 8px;
    flex-wrap: wrap;
    margin-bottom: 6px;
  }}
  .word {{ font-size: 19px; font-weight: 700; letter-spacing: 0.2px; color: #0f172a; }}
  .tags {{ display: flex; flex-wrap: wrap; gap: 4px; }}
  .tag {{ font-size: 12px; padding: 2px 7px; border-radius: 6px; font-weight: 600; }}
  .tag-pos {{ background: var(--pos-bg); color: var(--pos-ink); }}
  .tag-poly {{ background: var(--poly-bg); color: var(--poly-ink); }}
  .tag-unit {{ background: var(--unit-bg); color: var(--unit-ink); font-weight: 500; }}
  .meaning-row {{ margin: 3px 0; font-size: 15px; }}
  .pos {{ color: #1d4ed8; font-weight: 700; font-size: 14px; }}
  .sub-block {{
    margin-top: 8px;
    padding-top: 7px;
    border-top: 1px dashed #eaecf0;
    display: flex;
    gap: 8px;
    align-items: flex-start;
  }}
  .label {{
    flex: 0 0 auto;
    font-size: 12px;
    color: var(--muted);
    background: #f1f5f9;
    padding: 1px 6px;
    border-radius: 4px;
    margin-top: 2px;
  }}
  .chips {{ display: flex; flex-wrap: wrap; gap: 5px; }}
  .chip {{
    font-size: 13px;
    background: #f8fafc;
    border: 1px solid #e2e8f0;
    border-radius: 6px;
    padding: 1px 7px;
  }}
  .phrase-list {{ flex: 1; min-width: 0; }}
  .phrase-row {{ font-size: 14px; margin-bottom: 4px; word-break: break-word; }}
  .phrase-row:last-child {{ margin-bottom: 0; }}
  .phrase-row code {{
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 13.5px;
    background: #f3f4f6;
    padding: 1px 5px;
    border-radius: 4px;
    color: #111827;
  }}
  .phr-zh, .ctx-zh {{ color: var(--muted); }}
  body.quiz-mode .card:not(.revealed) .zh {{
    color: transparent;
    background: #e5e7eb;
    border-radius: 4px;
    user-select: none;
  }}
  body.quiz-mode .card {{ cursor: pointer; }}
  .hidden {{ display: none !important; }}
  .empty-note {{ color: var(--muted); font-size: 14px; padding: 12px; }}

  @page {{ size: 148mm 210mm; margin: 10mm 8mm; }}
  @media print {{
    body {{ background: #fff; font-size: 10.5pt; line-height: 1.42; }}
    .wrap {{ max-width: none; padding: 0; }}
    .toolbar, .quiz-tip {{ display: none !important; }}
    header.doc-title {{ border: none; border-bottom: 1.5px solid #1a1d23; border-radius: 0; padding: 0 0 8px; margin-bottom: 10px; }}
    .card, .unit-group, section {{ display: block !important; }}
    .hidden {{ display: block !important; }}
    #sec-units {{ break-before: page; }}
    .sec-title {{ break-after: avoid; margin-top: 10px; }}
    .unit-group h2 {{ break-after: avoid; }}
    .card {{ break-inside: avoid; border: 1px solid #d0d5dd; padding: 8px 10px; margin-bottom: 7px; border-radius: 6px; }}
    .word {{ font-size: 12.5pt; }}
    .meaning-row {{ font-size: 10.2pt; }}
    .phrase-row, .chip {{ font-size: 9.5pt; }}
    body.quiz-mode .card:not(.revealed) .zh {{ color: inherit !important; background: transparent !important; }}
  }}
</style>
</head>
<body>
<div class="wrap">
  <header class="doc-title">
    <h1>词达人考前精华速记</h1>
    <div class="stats">{len(units)} 个单元 · {len(records)} 词条（去重 {len(unique_words)} 词） · 跨词性 {multi_pos_cnt} · 同词性多义 {same_pos_cnt} · 搭配 {col_cnt} · 短语 {phr_cnt}</div>
  </header>

  <div class="toolbar">
    <div class="controls-row">
      <select id="unitFilter" aria-label="按单元筛选">{"".join(unit_opts)}</select>
      <input id="searchBox" type="search" placeholder="搜单词 / 中文 / 短语...">
    </div>
    <div class="pills">
      <button type="button" class="pill active" data-mode="focus">高频易混 ({len(focus_records)})</button>
      <button type="button" class="pill" data-mode="all">全部词条 ({len(records)})</button>
      <button type="button" class="pill" data-mode="pos">跨词性 ({multi_pos_cnt})</button>
      <button type="button" class="pill" data-mode="poly">同词性多义 ({same_pos_cnt})</button>
      <button type="button" class="pill" data-mode="col">有搭配</button>
      <button type="button" class="pill" id="quizBtn">隐藏中文自测</button>
    </div>
    <div class="quiz-tip">自测模式已开启：轻点任意单词卡片即可显示 / 隐藏中文释义。</div>
  </div>

  <section id="sec-focus">
    <div class="sec-title">一、高频易混与多义词（考前优先看）</div>
    {focus_cards}
  </section>

  <section id="sec-units">
    <div class="sec-title">二、全单元词汇与短语（按单元）</div>
    {"".join(unit_blocks)}
  </section>
</div>
<script>
(function () {{
  var mode = 'focus';
  var unitEl = document.getElementById('unitFilter');
  var searchEl = document.getElementById('searchBox');
  var secFocus = document.getElementById('sec-focus');
  var secUnits = document.getElementById('sec-units');
  var quizBtn = document.getElementById('quizBtn');

  function applyFilters() {{
    var unit = unitEl.value;
    var q = searchEl.value.trim().toLowerCase();
    var showFocusOnly = (mode === 'focus' && !unit && !q);
    secFocus.classList.toggle('hidden', mode !== 'focus' && !(unit || q) ? true : (mode !== 'focus'));
    secUnits.classList.toggle('hidden', showFocusOnly);

    var cards = document.querySelectorAll('.card');
    for (var i = 0; i < cards.length; i++) {{
      var c = cards[i];
      var inFocusSec = secFocus.contains(c);
      var ok = true;
      if (unit && c.getAttribute('data-unit') !== unit) ok = false;
      if (q && c.getAttribute('data-q').indexOf(q) === -1) ok = false;
      if (mode === 'pos' && c.getAttribute('data-pos') !== '1') ok = false;
      if (mode === 'poly' && c.getAttribute('data-poly') !== '1') ok = false;
      if (mode === 'col' && c.getAttribute('data-col') !== '1') ok = false;
      if (mode === 'focus' && !inFocusSec && !unit && !q) ok = false;
      c.classList.toggle('hidden', !ok);
    }}

    var groups = document.querySelectorAll('.unit-group');
    for (var g = 0; g < groups.length; g++) {{
      var visible = groups[g].querySelectorAll('.card:not(.hidden)').length;
      groups[g].classList.toggle('hidden', visible === 0);
    }}
  }}

  var modeBtns = document.querySelectorAll('.pill[data-mode]');
  for (var b = 0; b < modeBtns.length; b++) {{
    modeBtns[b].addEventListener('click', function () {{
      for (var k = 0; k < modeBtns.length; k++) modeBtns[k].classList.remove('active');
      this.classList.add('active');
      mode = this.getAttribute('data-mode');
      applyFilters();
    }});
  }}
  unitEl.addEventListener('change', applyFilters);
  searchEl.addEventListener('input', applyFilters);
  quizBtn.addEventListener('click', function () {{
    var on = document.body.classList.toggle('quiz-mode');
    this.classList.toggle('quiz-on', on);
    if (!on) {{
      var rev = document.querySelectorAll('.card.revealed');
      for (var i = 0; i < rev.length; i++) rev[i].classList.remove('revealed');
    }}
  }});
  document.addEventListener('click', function (ev) {{
    if (!document.body.classList.contains('quiz-mode')) return;
    var card = ev.target && ev.target.closest ? ev.target.closest('.card') : null;
    if (card) card.classList.toggle('revealed');
  }});
  applyFilters();
}})();
</script>
</body>
</html>
"""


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
        m_text = _format_meanings_plain(r["meanings"])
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


def _find_headless_browser() -> Optional[Path]:
    for cand in _BROWSER_CANDIDATES:
        if cand.is_file():
            return cand
    return None


def _render_pdf_from_html(html_path: Path, pdf_path: Path) -> bool:
    """Render HTML into a portrait A5 mobile-readable PDF via Edge/Chrome headless."""
    browser = _find_headless_browser()
    if browser is None:
        return False
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_pdf = pdf_path.with_suffix(".pdf.tmp")
    try:
        with tempfile.TemporaryDirectory(prefix="vocabgo_pdf_") as profile_dir:
            cmd = [
                str(browser),
                "--headless=new",
                "--disable-gpu",
                "--no-first-run",
                "--no-default-browser-check",
                f"--user-data-dir={profile_dir}",
                "--no-pdf-header-footer",
                f"--print-to-pdf={tmp_pdf}",
                html_path.resolve().as_uri(),
            ]
            kwargs: dict[str, Any] = {
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
                "timeout": 45,
                "check": False,
            }
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.run(cmd, **kwargs)
        if tmp_pdf.is_file() and tmp_pdf.stat().st_size > 1000:
            tmp_pdf.replace(pdf_path)
            return True
        if tmp_pdf.exists():
            tmp_pdf.unlink()
        return False
    except (OSError, subprocess.SubprocessError):
        if tmp_pdf.exists():
            try:
                tmp_pdf.unlink()
            except OSError:
                pass
        return False


def build_essence_outputs(
    src_root: Path | str,
    out_dir: Optional[Path | str] = None,
    unit_filter: str = "",
    make_pdf: bool = True,
) -> dict[str, Any]:
    """Generate phone-friendly PDF/HTML study notes and Anki TSV into src_root/考前精华."""
    src_root = Path(src_root).resolve()
    target_dir = Path(out_dir).resolve() if out_dir else (src_root / "考前精华")

    units, records = _load_unit_records(src_root, unit_filter=unit_filter)
    html_path = target_dir / "考前精华手机版.html"
    pdf_path = target_dir / "考前精华速记.pdf"
    anki_path = target_dir / "Anki词卡.tsv"

    _write_text_atomic(html_path, _build_mobile_html(units, records))
    _write_text_atomic(anki_path, _build_anki_tsv(records))

    files: list[Path] = []
    pdf_ok = False
    if make_pdf:
        pdf_ok = _render_pdf_from_html(html_path, pdf_path)
        if pdf_ok:
            files.append(pdf_path)
    files.extend([html_path, anki_path])

    for legacy_name in ("高频易混与多义词精华.md", "全单元词汇与短语总表.md"):
        legacy_path = target_dir / legacy_name
        if legacy_path.is_file():
            try:
                legacy_path.unlink()
            except OSError:
                pass

    return {
        "units": len(units),
        "total_entries": len(records),
        "unique_words": len({r["word"] for r in records}),
        "multi_pos": sum(1 for r in records if r["is_multi_pos"]),
        "same_pos_poly": sum(1 for r in records if r["is_same_pos_poly"]),
        "collocations": sum(len(r["collocations"]) for r in records),
        "phrases": sum(len(r["phrases"]) for r in records),
        "choices": sum(len(r["choices"]) for r in records),
        "pdf_generated": pdf_ok,
        "files": files,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="从 共享词库/*.json 生成手机易读版考前精华 (PDF / HTML / Anki)")
    parser.add_argument("--unit", default="", help="仅导出名称包含该关键字的单元（如 Unit6）")
    parser.add_argument("--out", default="", help="输出目录（默认项目根目录下的 考前精华/）")
    parser.add_argument("--no-pdf", action="store_true", help="仅生成手机版 HTML 与 Anki TSV，不调用浏览器生成 PDF")
    args = parser.parse_args(argv)

    here = Path(__file__).resolve().parent
    src_root = here.parent if here.name.lower() == "env" else here
    stats = build_essence_outputs(
        src_root,
        out_dir=args.out or None,
        unit_filter=args.unit,
        make_pdf=not args.no_pdf,
    )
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
