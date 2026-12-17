"""Stateless OpenAI-compatible text LLM fallback for hard VocabGo questions."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
from typing import Any, Optional
import urllib.error
import urllib.parse
import urllib.request


DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_TIMEOUT_SEC = 12.0

PRESET_PROVIDERS: tuple[tuple[str, str, str, str], ...] = (
    ("DeepSeek", "推荐，花费极低", "https://api.deepseek.com/v1", "deepseek-chat"),
    ("通义千问 Qwen", "阿里云百炼", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"),
    ("智谱 GLM", "BigModel", "https://open.bigmodel.cn/api/paas/v4", "glm-4-flash"),
    ("Kimi", "月之暗面 Moonshot", "https://api.moonshot.cn/v1", "moonshot-v1-8k"),
    ("硅基流动 SiliconFlow", "DeepSeek-V3", "https://api.siliconflow.cn/v1", "deepseek-ai/DeepSeek-V3"),
    ("OpenAI", "gpt-4o-mini", "https://api.openai.com/v1", "gpt-4o-mini"),
)

_PLACEHOLDER_KEYS = {
    "YOUR_API_KEY",
    "YOUR_DEEPSEEK_API_KEY",
    "YOUR_KEY",
    "SK-...",
    "你的API_KEY",
    "在这里填入API_KEY",
}


@dataclass(frozen=True)
class LLMConfig:
    """Connection config with secret api_key omitted from repr/str."""

    api_key: str = field(repr=False)
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    timeout_sec: float = DEFAULT_TIMEOUT_SEC

    @property
    def host(self) -> str:
        return urllib.parse.urlparse(self.base_url).netloc or self.base_url


def _is_usable_key(key: str) -> bool:
    cleaned = key.strip()
    if not cleaned:
        return False
    if cleaned.upper() in {p.upper() for p in _PLACEHOLDER_KEYS}:
        return False
    return True


def _parse_timeout(raw: Any) -> float:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_SEC
    return max(3.0, min(60.0, val))


def _read_file_dict(base_dir: Path | str) -> dict[str, Any]:
    cfg_path = Path(base_dir) / "data" / "llm_local.json"
    try:
        if cfg_path.is_file():
            loaded = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                return loaded
    except (OSError, ValueError):
        pass
    return {}


def _write_file_dict(base_dir: Path | str, payload: dict[str, Any]) -> Path:
    cfg_path = Path(base_dir) / "data" / "llm_local.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(cfg_path)
    return cfg_path


def load_config(base_dir: Path | str) -> Optional[LLMConfig]:
    """Load LLMConfig from env vars and/or optional data/llm_local.json."""
    file_data = _read_file_dict(base_dir)

    api_key = str(
        os.environ.get("VOCABGO_LLM_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or os.environ.get("DEEPSEEK_API_KEY")
        or file_data.get("api_key", "")
    ).strip()
    if not _is_usable_key(api_key):
        return None

    base_url = str(
        os.environ.get("VOCABGO_LLM_BASE_URL")
        or os.environ.get("OPENAI_BASE_URL")
        or file_data.get("base_url")
        or DEFAULT_BASE_URL
    ).strip() or DEFAULT_BASE_URL

    model = str(
        os.environ.get("VOCABGO_LLM_MODEL")
        or os.environ.get("OPENAI_MODEL")
        or file_data.get("model")
        or DEFAULT_MODEL
    ).strip() or DEFAULT_MODEL

    timeout_raw = (
        os.environ.get("VOCABGO_LLM_TIMEOUT")
        or file_data.get("timeout_sec")
        or DEFAULT_TIMEOUT_SEC
    )
    return LLMConfig(
        api_key=api_key,
        base_url=base_url,
        model=model,
        timeout_sec=_parse_timeout(timeout_raw),
    )


def read_local_meta(base_dir: Path | str) -> dict[str, Any]:
    """Read non-secret metadata from data/llm_local.json (never returns api_key)."""
    file_data = _read_file_dict(base_dir)
    raw_key = str(file_data.get("api_key", "")).strip()
    base_url = str(file_data.get("base_url") or DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL
    model = str(file_data.get("model") or DEFAULT_MODEL).strip() or DEFAULT_MODEL
    timeout_sec = _parse_timeout(file_data.get("timeout_sec") or DEFAULT_TIMEOUT_SEC)
    return {
        "has_key": _is_usable_key(raw_key),
        "base_url": base_url,
        "model": model,
        "timeout_sec": timeout_sec,
    }


def save_local_config(
    base_dir: Path | str,
    base_url: str,
    model: str,
    api_key: Optional[str] = None,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
) -> Path:
    """Persist OpenAI-compatible LLM config to data/llm_local.json atomically."""
    file_data = _read_file_dict(base_dir)
    existing_key = str(file_data.get("api_key", "")).strip()
    if api_key is None:
        final_key = existing_key
    else:
        raw_key = str(api_key).strip().strip('"\'')
        if raw_key.lower().startswith("bearer "):
            raw_key = raw_key[7:].strip()
        final_key = raw_key
    payload = {
        "api_key": final_key,
        "base_url": str(base_url or DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL,
        "model": str(model or DEFAULT_MODEL).strip() or DEFAULT_MODEL,
        "timeout_sec": _parse_timeout(timeout_sec),
    }
    return _write_file_dict(base_dir, payload)


def clear_local_config(base_dir: Path | str) -> Path:
    """Clear stored api_key in data/llm_local.json while keeping non-secret fields."""
    meta = read_local_meta(base_dir)
    return save_local_config(
        base_dir=base_dir,
        base_url=meta["base_url"],
        model=meta["model"],
        api_key="",
        timeout_sec=meta["timeout_sec"],
    )


def _extract_json_object(text: str) -> Optional[dict[str, Any]]:
    raw = text.strip()
    if not raw:
        return None
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.DOTALL).strip()
    for candidate in (raw,):
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(raw[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except ValueError:
            return None
    return None


def _coerce_int(val: Any) -> Optional[int]:
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, str) and val.strip().isdigit():
        return int(val.strip())
    return None


def _unique_valid_indices(raw_items: Any, limit: int) -> list[int]:
    if not isinstance(raw_items, list):
        return []
    seen: set[int] = set()
    result: list[int] = []
    for item in raw_items:
        num = _coerce_int(item)
        if num is None or num < 1 or num > limit or num in seen:
            return []
        seen.add(num)
        result.append(num)
    return result


def _norm_tile_text(text: str) -> str:
    return " ".join(str(text).strip().lower().split())


def _match_tile_sequence(raw_words: Any, raw_phrase: Any, tiles: list[str]) -> list[int]:
    tile_norms = [_norm_tile_text(t) for t in tiles]
    if isinstance(raw_words, list) and raw_words:
        used: set[int] = set()
        matched: list[int] = []
        for item in raw_words:
            if not isinstance(item, str) or not item.strip():
                return []
            target = _norm_tile_text(item)
            found = next(
                (i for i, tn in enumerate(tile_norms) if i not in used and tn == target),
                None,
            )
            if found is None:
                return []
            used.add(found)
            matched.append(found)
        return matched

    if isinstance(raw_phrase, str) and raw_phrase.strip():
        tokens = _norm_tile_text(raw_phrase).split()
        if not tokens:
            return []
        tile_tokens = [tn.split() for tn in tile_norms]
        used = set()
        matched = []
        pos = 0
        while pos < len(tokens):
            candidates = [
                (len(tt), i)
                for i, tt in enumerate(tile_tokens)
                if i not in used and tt and tokens[pos : pos + len(tt)] == tt
            ]
            if not candidates:
                return []
            candidates.sort(key=lambda x: (-x[0], x[1]))
            best_len, best_idx = candidates[0]
            used.add(best_idx)
            matched.append(best_idx)
            pos += best_len
        return matched

    return []


def _parse_fill_mask(mask: str) -> tuple[Optional[re.Pattern[str]], int]:
    """Compile spelling mask like 'ar - - - -' into (regex, exact_letter_len)."""
    s = str(mask or "").strip()
    if not s:
        return None, 0
    pattern_chars: list[str] = []
    for part in s.split():
        for ch in part:
            if ch in {"-", "_"}:
                pattern_chars.append("[A-Za-z]")
            elif ch.isascii() and ch.isalpha():
                pattern_chars.append(re.escape(ch.lower()))
    if not pattern_chars:
        return None, 0
    return re.compile("^" + "".join(pattern_chars) + "$", re.IGNORECASE), len(pattern_chars)


class LLMClient:
    """Stateless OpenAI-compatible text helper; falls back to None on any error."""

    def __init__(self, config: LLMConfig) -> None:
        self.config = config
        self.calls = 0
        self.hits = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.disabled_reason: Optional[str] = None

    def format_stats(self) -> str:
        return (
            f"本次调用 {self.calls} 次（命中 {self.hits} 次），"
            f"约 {self.prompt_tokens} input + {self.completion_tokens} output tokens"
        )

    def _chat(self, system_prompt: str, user_prompt: str, max_tokens: int = 64) -> Optional[str]:
        if self.disabled_reason is not None:
            return None
        base = self.config.base_url.rstrip("/")
        url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        payload = json.dumps(
            {
                "model": self.config.model,
                "temperature": 0,
                "max_tokens": max_tokens,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            },
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.config.api_key}",
            },
        )
        self.calls += 1
        try:
            with urllib.request.urlopen(req, timeout=self.config.timeout_sec) as resp:
                raw_body = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw_body)
            usage = data.get("usage")
            if isinstance(usage, dict):
                self.prompt_tokens += int(usage.get("prompt_tokens") or 0)
                self.completion_tokens += int(usage.get("completion_tokens") or 0)
            content = data["choices"][0]["message"]["content"]
            return str(content).strip() if content is not None else None
        except urllib.error.HTTPError as exc:
            try:
                exc.close()
            except Exception:
                pass
            if exc.code == 401:
                reason = "API Key 无效"
            elif exc.code == 402:
                reason = "余额不足"
            elif exc.code == 429:
                reason = "请求频率受限"
            else:
                reason = f"HTTP {exc.code}"
            if exc.code in (401, 402):
                self.disabled_reason = reason
                print(f"[AI兜底] 请求失败（{reason}），本次运行已自动关闭 AI 兜底，后续难题改由人工处理。")
            else:
                print(f"[AI兜底] 请求失败（{reason}），改由人工处理。")
            return None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, TypeError) as exc:
            print(f"[AI兜底] 请求失败（{type(exc).__name__}），改由人工处理。")
            return None

    def choose_meaning(
        self,
        target_word: str,
        sentence: str,
        options: list[tuple[int, str]],
        batch_words: Optional[list[str]] = None,
    ) -> Optional[int]:
        """Choose the single option orig_idx matching target_word in sentence."""
        if not options:
            return None
        lines = [f"目标词: {target_word}", f"句子: {sentence}"]
        if batch_words:
            lines.append(f"当前批次词表: {', '.join(batch_words)}")
        lines.append("选项:")
        for pos, (_, text) in enumerate(options, start=1):
            lines.append(f"{pos}. {text}")
        reply = self._chat(
            system_prompt=(
                "你是英语词汇助教。根据英文句子中方括号标出的目标词，"
                '选出最贴合该语境的唯一中文释义。只输出JSON：{"choice": 序号}，不要输出任何解释。'
            ),
            user_prompt="\n".join(lines),
            max_tokens=48,
        )
        if not reply:
            return None
        choice_num: Optional[int] = None
        obj = _extract_json_object(reply)
        if obj is not None:
            choice_num = _coerce_int(obj.get("choice"))
        else:
            m = re.fullmatch(r"\s*(\d+)\s*", reply)
            if m:
                choice_num = int(m.group(1))
        if choice_num is None or not (1 <= choice_num <= len(options)):
            return None
        self.hits += 1
        return options[choice_num - 1][0]

    def choose_collocations(
        self,
        word: str,
        needed: int,
        candidates: list[str],
        selected: Optional[list[str]] = None,
        hints: Optional[list[str]] = None,
    ) -> Optional[list[int]]:
        """Choose exactly `needed` 0-based indices of common collocations for `word`."""
        if needed <= 0 or not candidates or needed > len(candidates):
            return None
        lines = [f"目标词: {word}", f"还需选择数量: {needed}"]
        if selected:
            lines.append(f"已选中: {', '.join(selected)}")
        if hints:
            lines.append(f"本地词库提示: {', '.join(hints)}")
        lines.append("候选词:")
        for pos, label in enumerate(candidates, start=1):
            lines.append(f"{pos}. {label}")
        reply = self._chat(
            system_prompt=(
                "你是英语词汇搭配助教。从候选词中选出与目标词最常见搭配的词。"
                '数量必须严格等于还需选择数量。只输出JSON：{"choices": [序号...]}，不要输出任何解释。'
            ),
            user_prompt="\n".join(lines),
            max_tokens=64,
        )
        if not reply:
            return None
        obj = _extract_json_object(reply)
        if obj is None:
            return None
        nums = _unique_valid_indices(obj.get("choices"), len(candidates))
        if len(nums) != needed:
            return None
        self.hits += 1
        return [num - 1 for num in nums]

    def choose_phrase_order(
        self,
        zh_prompt: str,
        tiles: list[str],
        batch_words: Optional[list[str]] = None,
        min_words: int = 0,
        rejected: Optional[list[str]] = None,
    ) -> Optional[list[int]]:
        """Select and order 0-based tile indices forming the phrase matching zh_prompt."""
        if not tiles:
            return None
        lines = [f"中文提示: {zh_prompt}"]
        if batch_words:
            lines.append(f"当前批次词表: {', '.join(batch_words)}")
        if rejected:
            lines.append(f"已判错的答案（禁止再选）: {', '.join(rejected)}")
        has_article = bool({"a", "an", "the"} & {t.strip().lower() for t in tiles})
        if min_words > 0:
            lines.append(
                f"最少需选词块数: 至少 {min_words} 个（上次选的词块不够，页面还有空位或短语不完整，请检查是否漏了冠词 a/an/the 或介词/副词）"
            )
        elif has_article:
            lines.append(
                "提示: 词块中包含冠词 a/an/the；若组成可数名词短语（如 a computer screen / an air disaster），"
                "务必带上冠词不要省略；无关干扰词不要选。"
            )
        else:
            lines.append(
                "提示: 词块中可能含 1~2 个干扰词，只选能组成该中文含义的地道英文短语（至少 2 个词块，如 slip over），不要多选干扰词。"
            )
        lines.append("词块:")
        for text in tiles:
            lines.append(f"- {text}")
        reply = self._chat(
            system_prompt=(
                "你是英语短语搭配助教。根据中文提示，从给定词块中选出并按正确英文语序排列成地道英语短语"
                '（注意冠词 a/an/the 应在所修饰名词短语前，且不要省略固定词块里的冠词；不要选干扰词）。'
                '只输出JSON：{"words": ["词块1", "词块2", ...]}，每个词块必须原样取自给定列表，不要输出任何解释。'
            ),
            user_prompt="\n".join(lines),
            max_tokens=96,
        )
        if not reply:
            return None
        obj = _extract_json_object(reply)
        if obj is None:
            print("[AI兜底] 短语排列返回格式不符，转人工处理。")
            return None
        req_min = max(min_words, 2 if len(tiles) >= 2 else 1)
        matched = _match_tile_sequence(obj.get("words"), obj.get("phrase"), tiles)
        if matched and len(matched) >= req_min:
            self.hits += 1
            return matched
        nums = _unique_valid_indices(obj.get("order"), len(tiles))
        if nums and len(nums) >= req_min:
            self.hits += 1
            return [num - 1 for num in nums]
        if min_words == 0 and len(tiles) >= 2 and (len(matched) == 1 or len(nums) == 1):
            return self.choose_phrase_order(
                zh_prompt=zh_prompt,
                tiles=tiles,
                batch_words=batch_words,
                min_words=2,
                rejected=rejected,
            )
        print("[AI兜底] 短语排列返回格式不符，转人工处理。")
        return None

    def choose_fill_blank(
        self,
        mask: str,
        zh_prompt: str,
        context_words: list[str],
        batch_words: Optional[list[str]] = None,
        sentence: str = "",
        rejected: Optional[list[str]] = None,
        _retry_hint: str = "",
    ) -> Optional[str]:
        """Return a pure-ASCII candidate word matching the spelling mask and hints."""
        mask_re, target_len = _parse_fill_mask(mask)
        lines = [f"字母掩码: {mask}"]
        if mask_re is not None and target_len > 0:
            lines.append(
                f"严格字数要求: 必须正好 {target_len} 个英文字母，严格匹配掩码 {mask}"
                "（每个 - 或 _ 代表 1 个字母，注意第三人称单数 -s/-es、过去式/过去分词或复数变形）。"
            )
        if zh_prompt:
            lines.append(f"中文提示: {zh_prompt}")
        if sentence:
            lines.append(f"完整题面: {sentence}")
        elif context_words:
            lines.append(f"句子上下文: {' '.join(context_words)}")
        if batch_words:
            lines.append(f"当前批次词表: {', '.join(batch_words)}")
        if rejected:
            lines.append(f"已判错的答案（禁止再填）: {', '.join(rejected)}")
        if _retry_hint:
            lines.append(_retry_hint)
        reply = self._chat(
            system_prompt=(
                "你是英语拼写助教。根据字母掩码、中文提示和上下文给出唯一的完整英文单词（注意时态、单复数和严格匹配字母个数）。"
                '只输出JSON：{"word": "单词"}，不要输出任何解释。'
            ),
            user_prompt="\n".join(lines),
            max_tokens=48,
        )
        if not reply:
            return None
        obj = _extract_json_object(reply)
        if obj is None:
            print("[AI兜底] 拼写填空返回格式不符，转人工处理。")
            return None
        raw_word = str(obj.get("word") or "").strip()
        if not re.fullmatch(r"[A-Za-z]+", raw_word):
            print("[AI兜底] 拼写填空未返回有效英文单词，转人工处理。")
            return None
        if mask_re is not None and (len(raw_word) != target_len or not mask_re.match(raw_word)):
            if not _retry_hint:
                return self.choose_fill_blank(
                    mask=mask,
                    zh_prompt=zh_prompt,
                    context_words=context_words,
                    batch_words=batch_words,
                    sentence=sentence,
                    rejected=rejected,
                    _retry_hint=(
                        f'上次回答 "{raw_word}"（{len(raw_word)} 个字母）不符合掩码 {mask}（要求正好 {target_len} 个字母）。'
                        "请重新输出符合该字母数和掩码的正确变形单词（如第三人称单数/过去式/过去分词/复数）。"
                    ),
                )
            print(
                f"[AI兜底] 拼写填空返回「{raw_word}」({len(raw_word)}字母)不符掩码 {mask}(需{target_len}字母)，转人工处理。"
            )
            return None
        self.hits += 1
        return raw_word.lower()
