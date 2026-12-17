"""Windows WASAPI loopback audio capture and local closed-set word recognition."""

from __future__ import annotations

import base64
import difflib
import importlib.util
import os
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Callable, Optional

import numpy as np

try:
    import pyaudiowpatch as pyaudio
    _PYAUDIO_IMPORT_ERROR: Optional[Exception] = None
except ImportError as exc:  # pragma: no cover - depends on local environment
    pyaudio = None  # type: ignore[assignment]
    _PYAUDIO_IMPORT_ERROR = exc


_SAPI_EN_CACHE: Optional[bool] = None
_SAPI_DETAIL_CACHE: str = ""
_WHISPER_MODEL = None
_WHISPER_LOAD_FAILED: bool = False
_LAST_LOOPBACK_ERROR: str = ""


def get_last_loopback_error() -> str:
    return _LAST_LOOPBACK_ERROR


def _configure_hf_mirror(endpoint: str = "https://hf-mirror.com") -> None:
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    os.environ.setdefault("HF_HUB_ENABLE_HF_TRANSFER", "0")
    if endpoint:
        os.environ["HF_ENDPOINT"] = endpoint
        consts = sys.modules.get("huggingface_hub.constants")
        if consts is not None and hasattr(consts, "ENDPOINT"):
            setattr(consts, "ENDPOINT", endpoint)


def is_whisper_model_cached(model_name: str = "tiny.en") -> bool:
    """Fast filesystem check for locally cached Systran/faster-whisper snapshot."""
    hub_dir = (
        os.environ.get("HF_HUB_CACHE")
        or (os.path.join(os.environ["HF_HOME"], "hub") if os.environ.get("HF_HOME") else "")
        or os.path.join(str(Path.home()), ".cache", "huggingface", "hub")
    )
    snap_dir = Path(hub_dir) / f"models--Systran--faster-whisper-{model_name}" / "snapshots"
    if not snap_dir.is_dir():
        return False
    return any((child / "model.bin").is_file() for child in snap_dir.iterdir() if child.is_dir())


def _run_ps_encoded(script: str, env_extra: Optional[dict[str, str]] = None, timeout: float = 20.0) -> tuple[int, str, str]:
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=timeout,
    )
    return (proc.returncode, proc.stdout.strip(), proc.stderr.strip())


def _check_sapi_en(force: bool = False) -> tuple[bool, str]:
    global _SAPI_EN_CACHE, _SAPI_DETAIL_CACHE
    if _SAPI_EN_CACHE is not None and not force:
        return (_SAPI_EN_CACHE, _SAPI_DETAIL_CACHE)

    ps_script = (
        "Add-Type -AssemblyName System.Speech; "
        "$recs = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers() | "
        "Where-Object { $_.Culture.Name -like 'en*' }; "
        "if ($recs) { ($recs | ForEach-Object { $_.Culture.Name + ':' + $_.Name }) -join '; ' }"
    )
    try:
        rc, out, err = _run_ps_encoded(ps_script, timeout=12.0)
        if rc == 0 and out:
            _SAPI_EN_CACHE = True
            _SAPI_DETAIL_CACHE = out
        else:
            _SAPI_EN_CACHE = False
            _SAPI_DETAIL_CACHE = err or "未检测到英文 SAPI 识别器"
    except Exception as exc:
        _SAPI_EN_CACHE = False
        _SAPI_DETAIL_CACHE = f"SAPI 检测异常: {exc}"
    return (_SAPI_EN_CACHE, _SAPI_DETAIL_CACHE)


def _find_loopback_devices(pa) -> list[dict]:
    """Return candidate WASAPI loopback devices, default output loopback first."""
    devices: list[dict] = []
    seen_indices: set[int] = set()
    try:
        dev = pa.get_default_wasapi_loopback()
        if dev and int(dev.get("maxInputChannels", 0)) > 0:
            idx = int(dev["index"])
            devices.append(dev)
            seen_indices.add(idx)
    except Exception:
        pass
    try:
        wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        wasapi_idx = wasapi["index"]
        for i in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(i)
            if (
                info.get("hostApi") == wasapi_idx
                and info.get("isLoopbackDevice", False)
                and int(info.get("maxInputChannels", 0)) > 0
            ):
                idx = int(info.get("index", i))
                if idx not in seen_indices:
                    devices.append(info)
                    seen_indices.add(idx)
    except Exception:
        pass
    return devices


def _open_loopback_stream(pa, dev: dict, callback=None):
    """Open a WASAPI loopback stream with format/buffer/channel fallbacks."""
    dev_idx = int(dev["index"])
    channels = max(1, int(dev.get("maxInputChannels", 2)))
    src_rate = max(8000, int(round(float(dev.get("defaultSampleRate", 48000)))))
    frames = max(512, int(src_rate * 0.02))

    attempts: list[tuple[int, bool, int, int, int]] = [
        (pyaudio.paInt16, False, channels, src_rate, frames),
        (pyaudio.paFloat32, True, channels, src_rate, frames),
        (pyaudio.paFloat32, True, channels, src_rate, 0),
    ]
    if channels > 2:
        attempts.extend([
            (pyaudio.paFloat32, True, 2, src_rate, 0),
            (pyaudio.paInt16, False, 2, src_rate, 0),
        ])

    last_exc: Optional[Exception] = None
    for fmt, use_float32, ch, rate, fpb in attempts:
        try:
            kwargs = dict(
                format=fmt,
                channels=ch,
                rate=rate,
                input=True,
                input_device_index=dev_idx,
                frames_per_buffer=fpb,
            )
            if callback is not None:
                kwargs["stream_callback"] = callback
            stream = pa.open(**kwargs)
            return stream, use_float32, ch, rate
        except Exception as exc:
            last_exc = exc
    assert last_exc is not None
    raise last_exc


def check_audio_capabilities() -> dict:
    """Check WASAPI loopback capture, Windows SAPI en-US, and optional faster-whisper."""
    loopback_ok = False
    loopback_detail = ""

    if pyaudio is None:
        loopback_detail = f"未安装 pyaudiowpatch ({_PYAUDIO_IMPORT_ERROR})"
    else:
        pa = None
        try:
            pa = pyaudio.PyAudio()
            devs = _find_loopback_devices(pa)
            if not devs:
                loopback_detail = "未找到可用的 WASAPI 回环输出设备"
            else:
                last_open_err: Optional[Exception] = None
                for dev in devs:
                    test_stream = None
                    try:
                        test_stream, _, ch, rate = _open_loopback_stream(pa, dev)
                        test_stream.close()
                        test_stream = None
                        loopback_ok = True
                        name = str(dev.get("name") or "默认回环设备")
                        loopback_detail = f"{name} 可用 ({rate}Hz/{ch}ch)"
                        break
                    except Exception as exc:
                        last_open_err = exc
                    finally:
                        if test_stream is not None:
                            try:
                                test_stream.close()
                            except Exception:
                                pass
                if not loopback_ok and last_open_err is not None:
                    loopback_detail = f"回环流打开失败: {type(last_open_err).__name__}: {last_open_err}"
        except Exception as exc:
            loopback_detail = f"WASAPI 初始化失败: {exc}"
        finally:
            if pa is not None:
                try:
                    pa.terminate()
                except Exception:
                    pass

    sapi_en, sapi_detail = _check_sapi_en()
    whisper_ok = importlib.util.find_spec("faster_whisper") is not None
    whisper_model_ok = bool(whisper_ok and (_WHISPER_MODEL is not None or is_whisper_model_cached()))

    details = f"loopback={loopback_detail}; sapi_en={sapi_detail}; whisper={'installed' if whisper_ok else 'not installed'}"
    return {
        "loopback": loopback_ok,
        "sapi_en": sapi_en,
        "whisper": whisper_ok,
        "whisper_model": whisper_model_ok,
        "details": details,
    }


def _resample_to_16k_mono(samples: np.ndarray, src_rate: int, channels: int) -> np.ndarray:
    if samples.size == 0:
        return np.zeros(0, dtype=np.float32)

    if channels > 1:
        usable = (samples.size // channels) * channels
        samples = samples[:usable].reshape(-1, channels).mean(axis=1)

    if src_rate == 16000 or samples.size < 2:
        return samples.astype(np.float32, copy=False)

    dst_len = max(1, int(round(samples.size * 16000.0 / float(src_rate))))
    src_idx = np.linspace(0.0, float(samples.size - 1), num=samples.size, dtype=np.float64)
    dst_idx = np.linspace(0.0, float(samples.size - 1), num=dst_len, dtype=np.float64)
    return np.interp(dst_idx, src_idx, samples).astype(np.float32)


def record_loopback_wav(
    out_path: str,
    duration_sec: float = 2.4,
    trigger_fn: Optional[Callable[[], None]] = None,
    pre_delay: float = 0.08,
) -> tuple[bool, float]:
    """Capture WASAPI loopback output to a mono 16kHz 16-bit PCM WAV file."""
    global _LAST_LOOPBACK_ERROR
    _LAST_LOOPBACK_ERROR = ""
    if pyaudio is None:
        _LAST_LOOPBACK_ERROR = "未安装 pyaudiowpatch"
        return (False, 0.0)

    pa = None
    stream = None
    chunks: list[bytes] = []
    lock = threading.Lock()
    use_float32 = False
    channels = 2
    src_rate = 48000

    try:
        pa = pyaudio.PyAudio()
        devs = _find_loopback_devices(pa)
        if not devs:
            _LAST_LOOPBACK_ERROR = "未找到可用 WASAPI 回环设备"
            return (False, 0.0)

        def _callback(in_data, _frame_count, _time_info, _status):
            if in_data:
                with lock:
                    chunks.append(in_data)
            return (None, pyaudio.paContinue)

        last_exc: Optional[Exception] = None
        for dev in devs:
            try:
                stream, use_float32, channels, src_rate = _open_loopback_stream(pa, dev, callback=_callback)
                break
            except Exception as exc:
                last_exc = exc
        if stream is None:
            _LAST_LOOPBACK_ERROR = f"打开回环流失败 ({type(last_exc).__name__}: {last_exc})" if last_exc else "打开回环流失败"
            return (False, 0.0)

        stream.start_stream()
        start_t = time.monotonic()

        if trigger_fn is not None:
            if pre_delay > 0:
                time.sleep(pre_delay)
            trigger_fn()

        saw_speech = False
        silence_since: Optional[float] = None
        checked_chunks = 0
        while time.monotonic() - start_t < duration_sec:
            time.sleep(0.05)
            with lock:
                new_bytes = b"".join(chunks[checked_chunks:])
                checked_chunks = len(chunks)
            if not new_bytes:
                continue
            if use_float32:
                chunk_arr = np.frombuffer(new_bytes, dtype=np.float32)
            else:
                chunk_arr = np.frombuffer(new_bytes, dtype=np.int16).astype(np.float32) / 32768.0
            chunk_rms = float(np.sqrt(np.mean(np.square(chunk_arr)))) if chunk_arr.size else 0.0
            now = time.monotonic()
            if chunk_rms >= 0.015:
                saw_speech = True
                silence_since = None
            elif saw_speech and chunk_rms < 0.008:
                if silence_since is None:
                    silence_since = now
                elif now - silence_since >= 0.45 and now - start_t >= 1.05:
                    break

        stream.stop_stream()
        stream.close()
        stream = None
    except Exception as exc:
        _LAST_LOOPBACK_ERROR = f"回环录音异常 ({type(exc).__name__}: {exc})"
        return (False, 0.0)
    finally:
        if stream is not None:
            try:
                stream.stop_stream()
                stream.close()
            except Exception:
                pass
        if pa is not None:
            try:
                pa.terminate()
            except Exception:
                pass

    with lock:
        raw = b"".join(chunks)

    if not raw:
        _LAST_LOOPBACK_ERROR = "回环流已打开但未收到音频数据（请确认未静音且默认输出设备与微信一致）"
        return (True, 0.0)

    if use_float32:
        arr = np.frombuffer(raw, dtype=np.float32)
        arr = np.clip(arr, -1.0, 1.0)
    else:
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0

    mono_16k = _resample_to_16k_mono(arr, src_rate=src_rate, channels=channels)
    if mono_16k.size == 0:
        return (True, 0.0)

    rms = float(np.sqrt(np.mean(np.square(mono_16k))))
    rms = max(0.0, min(1.0, rms))
    peak = float(np.max(np.abs(mono_16k)))
    if peak > 0.002 and peak < 0.85:
        gain = min(8.0, 0.85 / peak)
        mono_16k = np.clip(mono_16k * gain, -1.0, 1.0)
    pcm16 = np.clip(np.round(mono_16k * 32767.0), -32768, 32767).astype(np.int16)

    out_dir = os.path.dirname(os.path.abspath(out_path))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    with wave.open(out_path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(pcm16.tobytes())

    return (True, rms)


def _normalize_candidates(candidates: list[str]) -> list[str]:
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in candidates:
        word = item.strip()
        if not word or not word.isascii():
            continue
        if not any(ch.isalpha() for ch in word):
            continue
        key = word.lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(word)
    return cleaned


def _recognize_sapi(wav_path: str, candidates: list[str]) -> tuple[Optional[str], float]:
    sapi_ok, _ = _check_sapi_en()
    if not sapi_ok:
        return (None, 0.0)

    cand_file: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".txt",
            encoding="utf-8",
            delete=False,
        ) as tf:
            tf.write("\n".join(candidates))
            cand_file = tf.name

        ps_script = (
            "Add-Type -AssemblyName System.Speech; "
            "$culture = [System.Globalization.CultureInfo]::GetCultureInfo('en-US'); "
            "$cands = [System.IO.File]::ReadAllLines($env:VOCABGO_CAND_FILE, [System.Text.Encoding]::UTF8) | "
            "Where-Object { -not [string]::IsNullOrWhiteSpace($_) }; "
            "if (-not $cands) { exit 0 }; "
            "$engine = New-Object System.Speech.Recognition.SpeechRecognitionEngine($culture); "
            "try { "
            "  $choices = New-Object System.Speech.Recognition.Choices; "
            "  foreach ($w in $cands) { $choices.Add([string]$w.Trim()) }; "
            "  $gb = New-Object System.Speech.Recognition.GrammarBuilder($choices); "
            "  $gb.Culture = $culture; "
            "  $grammar = New-Object System.Speech.Recognition.Grammar($gb); "
            "  $engine.LoadGrammar($grammar); "
            "  $engine.SetInputToWaveFile($env:VOCABGO_WAV_PATH); "
            "  $bestText = ''; $bestConf = -1.0; "
            "  for ($i = 0; $i -lt 8; $i++) { "
            "    $res = $engine.Recognize(); "
            "    if ($res -eq $null) { break }; "
            "    if ($res.Text -and [double]$res.Confidence -gt $bestConf) { "
            "      $bestText = $res.Text; $bestConf = [double]$res.Confidence; "
            "    } "
            "  } "
            "  if ($bestText) { "
            "    $confStr = $bestConf.ToString('F4', [System.Globalization.CultureInfo]::InvariantCulture); "
            "    Write-Output ('TEXT|' + $bestText + '|' + $confStr); "
            "  } "
            "} finally { "
            "  $engine.Dispose(); "
            "}"
        )

        rc, out, _ = _run_ps_encoded(
            ps_script,
            env_extra={
                "VOCABGO_WAV_PATH": os.path.abspath(wav_path),
                "VOCABGO_CAND_FILE": cand_file,
            },
            timeout=15.0,
        )
        if rc != 0 or not out:
            return (None, 0.0)

        for line in out.splitlines():
            if line.startswith("TEXT|"):
                parts = line.split("|", 2)
                if len(parts) == 3:
                    word = parts[1].strip()
                    try:
                        conf = float(parts[2])
                    except ValueError:
                        conf = 0.0
                    # Map back to canonical candidate spelling
                    lookup = {c.lower(): c for c in candidates}
                    canonical = lookup.get(word.lower(), word)
                    return (canonical, max(0.0, min(1.0, conf)))
        return (None, 0.0)
    except Exception:
        return (None, 0.0)
    finally:
        if cand_file and os.path.exists(cand_file):
            try:
                os.remove(cand_file)
            except OSError:
                pass


def _phonetic_key(word: str) -> str:
    """Lightweight English phonetic normalization for fuzzy Whisper fallback matching."""
    s = "".join(ch for ch in word.lower() if ch.isalpha())
    replacements = [
        ("ph", "f"),
        ("ck", "k"),
        ("qu", "kw"),
        ("gh", ""),
        ("kn", "n"),
        ("wr", "r"),
        ("tion", "shn"),
        ("sion", "zhn"),
        ("x", "ks"),
        ("c", "k"),
        ("z", "s"),
    ]
    for old, new in replacements:
        s = s.replace(old, new)
    # Collapse consecutive duplicate letters
    dedup: list[str] = []
    for ch in s:
        if not dedup or dedup[-1] != ch:
            dedup.append(ch)
    return "".join(dedup)


def _match_candidate_fuzzy(transcript: str, candidates: list[str]) -> tuple[Optional[str], float]:
    tokens = ["".join(ch for ch in tok.lower() if ch.isalpha() or ch in "-'") for tok in transcript.split()]
    tokens = [t for t in tokens if t]
    if not tokens:
        return (None, 0.0)

    joined = " ".join(tokens)
    best_word: Optional[str] = None
    best_score = 0.0

    for cand in candidates:
        c_low = cand.lower()
        c_phon = _phonetic_key(cand)

        if c_low in tokens or c_low == joined:
            return (cand, 0.95)

        local_best = difflib.SequenceMatcher(None, joined, c_low).ratio()
        for tok in tokens:
            seq_r = difflib.SequenceMatcher(None, tok, c_low).ratio()
            t_phon = _phonetic_key(tok)
            phon_r = difflib.SequenceMatcher(None, t_phon, c_phon).ratio() if (t_phon and c_phon) else 0.0
            pref_len = 0
            for a, b in zip(tok, c_low):
                if a == b:
                    pref_len += 1
                else:
                    break
            pref_r = pref_len / max(1, max(len(tok), len(c_low)))
            score = 0.55 * seq_r + 0.30 * phon_r + 0.15 * pref_r
            if score > local_best:
                local_best = score

        if local_best > best_score:
            best_score = local_best
            best_word = cand

    if best_word is None or best_score < 0.35:
        return (None, 0.0)
    return (best_word, max(0.0, min(1.0, best_score)))


def _load_wav_16k_float32(wav_path: str) -> Optional[np.ndarray]:
    try:
        with wave.open(wav_path, "rb") as wf:
            if wf.getsampwidth() != 2:
                return None
            channels = max(1, int(wf.getnchannels()))
            rate = max(8000, int(wf.getframerate()))
            raw = wf.readframes(wf.getnframes())
    except (OSError, wave.Error):
        return None
    if not raw:
        return None
    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    mono_16k = _resample_to_16k_mono(arr, src_rate=rate, channels=channels)
    return mono_16k if mono_16k.size > 0 else None


def prepare_whisper_model(verbose: bool = True) -> bool:
    """Load tiny.en from local cache or download once via HF mirror before importing huggingface_hub."""
    global _WHISPER_MODEL, _WHISPER_LOAD_FAILED
    if _WHISPER_MODEL is not None:
        return True
    if importlib.util.find_spec("faster_whisper") is None:
        return False

    _configure_hf_mirror(os.environ.get("HF_ENDPOINT") or "https://hf-mirror.com")
    try:
        from faster_whisper import WhisperModel  # type: ignore[import-not-found]
    except Exception as exc:
        _WHISPER_LOAD_FAILED = True
        if verbose:
            print(f"[听音识别] 本地离线语音模块加载失败（{type(exc).__name__}），改用 Windows 语音 + 人工辅助。")
        return False

    try:
        _WHISPER_MODEL = WhisperModel("tiny.en", device="cpu", compute_type="int8", local_files_only=True)
        _WHISPER_LOAD_FAILED = False
        return True
    except Exception:
        pass

    endpoints = [os.environ.get("HF_ENDPOINT") or "https://hf-mirror.com"]
    if endpoints[0] != "https://huggingface.co":
        endpoints.append("https://huggingface.co")
    if verbose:
        print("[听音识别] 首次使用离线语音模型，正在从国内镜像下载 tiny.en（约 75MB，仅需一次）...")

    last_exc: Optional[Exception] = None
    for ep in endpoints:
        try:
            _configure_hf_mirror(ep)
            _WHISPER_MODEL = WhisperModel("tiny.en", device="cpu", compute_type="int8")
            _WHISPER_LOAD_FAILED = False
            if verbose:
                print("[听音识别] 本地离线语音模型 tiny.en 已就绪。")
            return True
        except Exception as exc:
            last_exc = exc

    _WHISPER_LOAD_FAILED = True
    if verbose:
        err_name = type(last_exc).__name__ if last_exc is not None else "Error"
        print(
            f"[听音识别] 本地离线语音模型加载失败（{err_name}），本次改用 Windows 内置语音 + 人工辅助"
            "（若系统弹出防火墙提示请点允许，或稍后在菜单选 3 重试）。"
        )
    return False


def _recognize_whisper(wav_path: str, candidates: list[str]) -> tuple[Optional[str], float]:
    if _WHISPER_MODEL is None:
        if _WHISPER_LOAD_FAILED or importlib.util.find_spec("faster_whisper") is None:
            return (None, 0.0)
        if not prepare_whisper_model(verbose=True):
            return (None, 0.0)
    elif importlib.util.find_spec("faster_whisper") is None:
        return (None, 0.0)

    try:
        _configure_hf_mirror("")
        audio_input = _load_wav_16k_float32(wav_path)
        prompt = f"English vocabulary word: {', '.join(candidates)}."
        segments, _info = _WHISPER_MODEL.transcribe(
            audio_input if audio_input is not None else wav_path,
            language="en",
            initial_prompt=prompt,
            beam_size=3,
            vad_filter=False,
            condition_on_previous_text=False,
            temperature=0.0,
        )
        text = " ".join(seg.text.strip() for seg in segments).strip()
        if not text:
            return (None, 0.0)
        return _match_candidate_fuzzy(text, candidates)
    except Exception:
        return (None, 0.0)


def _sapi_retry_speed(wav_path, candidates, speed):
    with wave.open(wav_path, "rb") as src:
        if src.getsampwidth() != 2 or src.getnchannels() != 1:
            return None, 0.0
        rate = src.getframerate()
        samples = np.frombuffer(src.readframes(src.getnframes()), dtype=np.int16)
    if not samples.size:
        return None, 0.0
    slow = np.interp(np.arange(0, samples.size, speed), np.arange(samples.size), samples)
    padded = np.pad(slow.astype(np.int16), (int(rate * .4), int(rate * .8)))
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "slow.wav")
        with wave.open(path, "wb") as out:
            out.setparams((1, 2, rate, 0, "NONE", "NONE"))
            out.writeframes(padded.tobytes())
        return _recognize_sapi(path, candidates)


def recognize_word_from_wav(
    wav_path: str,
    candidates: list[str],
    engine: str = "auto",
) -> tuple[str | None, float, str]:
    """Recognize which candidate English word was spoken in wav_path."""
    cleaned = _normalize_candidates(candidates)
    if not cleaned or not wav_path or not os.path.isfile(wav_path):
        return (None, 0.0, "none")

    mode = (engine or "auto").lower()
    if mode == "whisper":
        word, conf = _recognize_whisper(wav_path, cleaned)
        return (word, conf, "whisper")

    # auto mode: prefer in-RAM Whisper first when installed (~0.15s, no PowerShell spawn)
    w_word: Optional[str] = None
    w_conf = 0.0
    if mode == "auto" and importlib.util.find_spec("faster_whisper") is not None:
        w_word, w_conf = _recognize_whisper(wav_path, cleaned)
        if w_word is not None and w_conf >= 0.45:
            return (w_word, w_conf, "whisper")

    sapi_word, sapi_conf = _recognize_sapi(wav_path, cleaned)
    for speed in (.86, 1.10):
        if sapi_word and sapi_conf >= .45:
            break
        word, confidence = _sapi_retry_speed(wav_path, cleaned, speed)
        if word and confidence > sapi_conf:
            sapi_word, sapi_conf = word, confidence
    if mode == "sapi" or (sapi_word is not None and sapi_conf >= 0.45):
        return (sapi_word, sapi_conf, "sapi")

    if w_word is not None and (sapi_word is None or w_conf > sapi_conf):
        return (w_word, w_conf, "whisper")
    if sapi_word is not None:
        return (sapi_word, sapi_conf, "sapi")
    return (None, 0.0, "none")


if __name__ == "__main__":
    if "--prepare-whisper" in sys.argv[1:]:
        raise SystemExit(0 if prepare_whisper_model(verbose=True) else 1)
