"""Export an anonymized shareable zip with core code and all valid shared wordpacks."""

from __future__ import annotations

from pathlib import Path
import sys
import zipfile

import wordpacks


ARCHIVE_ROOT = "词达人"

ROOT_FILES = [
    "运行.bat",
    "使用教程.txt",
]

ENV_FILES = [
    "README.md",
    "requirements.txt",
    "audio_asr.py",
    "export_essence.py",
    "llm_fallback.py",
    "solver.py",
    "test_solver.py",
    "test_runner.py",
    "vocabgo_bot.py",
    "win_uia.py",
    "wordpacks.py",
]

CORE_FILES = ROOT_FILES + [f"env/{rel}" for rel in ENV_FILES]


def build_share_zip(src_root: Path, out_zip: Path) -> list[str]:
    """Bundle root files, env code, and valid 共享词库/*.json into out_zip atomically."""
    src_root = Path(src_root).resolve()
    out_zip = Path(out_zip).resolve()

    missing = [rel for rel in CORE_FILES if not (src_root / rel).is_file()]
    if missing:
        raise FileNotFoundError(f"Missing core files: {', '.join(missing)}")

    entries: list[tuple[Path, str]] = [
        (src_root / rel, f"{ARCHIVE_ROOT}/{rel}") for rel in CORE_FILES
    ]

    packs_dir = src_root / "共享词库"
    if packs_dir.is_dir():
        for json_path in sorted(packs_dir.glob("*.json")):
            try:
                pack = wordpacks.read_pack(json_path)
            except (OSError, ValueError) as exc:
                print(f"[导出] 已跳过无法读取的词库 {json_path.name}: {exc}")
                continue
            if not pack:
                print(f"[导出] 已跳过空词库: {json_path.name}")
                continue
            entries.append((json_path, f"{ARCHIVE_ROOT}/共享词库/{json_path.name}"))

    out_zip.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = out_zip.with_suffix(".zip.tmp")
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for file_path, arcname in entries:
                zf.write(file_path, arcname)
        tmp_zip.replace(out_zip)
    except Exception:
        if tmp_zip.exists():
            tmp_zip.unlink()
        raise

    return [arcname for _, arcname in entries]


def main(argv: list[str] | None = None) -> int:
    here = Path(__file__).resolve().parent
    src_root = here.parent if here.name.lower() == "env" else here
    out_zip = Path(argv[0]) if argv else (src_root.parent / "词达人.zip")
    archived = build_share_zip(src_root, out_zip)
    unit_files = [name for name in archived if name.startswith(f"{ARCHIVE_ROOT}/共享词库/")]
    print(f"[导出完成] {out_zip}")
    print(f"  共打包 {len(archived)} 个文件（含 {len(unit_files)} 个单元词库，已排除 data/ 与本机密钥）：")
    for name in archived:
        print(f"    - {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
