"""Opt-in, local-only recognition. Observations are transient, never report payloads."""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import filematch, probe
from .media_process import capture
from .tree import digest, require

_INPUT = ["-v", "error", "-protocol_whitelist", "file", "-format_whitelist", probe.FORMATS]
_WORKER = [sys.executable, "-I", "-B", str(Path(__file__).with_name("clue_speech.py"))]
# Keep the frame on screen at the seek point, including the last frame of low-rate video.
_FRAME = (
    "fps=1:start_time=0:round=up,"
    "scale='min(1920,iw)':'min(1080,ih)':force_original_aspect_ratio=decrease,format=gray"
)
_FAILURES = (
    OSError,
    RuntimeError,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    OverflowError,
    subprocess.SubprocessError,
)


def valid_lang(lang: str) -> bool:
    """Accept explicit language codes only, without paths, switches or Tesseract configs."""
    if not isinstance(lang, str):
        return False
    codes = lang.split("+")
    return (
        1 <= len(codes) <= 8
        and len(set(codes)) == len(codes)
        and all(re.fullmatch(r"[a-z]{3}(?:_[a-z]{3,4}){0,2}", code) for code in codes)
        and not {"equ", "osd"}.intersection(codes)
    )


def _sha256(path):
    require(path.is_file() and not path.is_symlink(), "missing tool or model")
    st = path.stat()
    require(0 < st.st_size <= 512 * 1024 * 1024, "invalid tool or model size")
    return filematch._digest(path, filematch._key(st))["sha256"]


def _executable(name):
    # A mise shim can start a download even for --version. Use an installed tool from PATH.
    executable = shutil.which(name)
    require(executable and Path(executable).resolve().name != "mise", "missing local tool")
    return executable


def available(name: str) -> bool:
    """Check for a direct local command without executing the tool or a lazy installer."""
    try:
        return bool(_executable(name))
    except _FAILURES:
        return False


def _tool(name):
    executable = _executable(name)
    arg = "--version" if name == "tesseract" else "-version"
    raw = capture([executable, arg], limit=65536, timeout=5).decode()
    version = re.match(name + r" (?:version )?([A-Za-z0-9.+_-]{1,80})(?:\s|$)", raw)
    require(version, "invalid tool version")
    return dict(version=version[1], sha256=_sha256(Path(executable).resolve()))


def _engine(source, data=None, lang=None):
    tools = {name: _tool(name) for name in ("ffmpeg", "ffprobe")}
    if source == "ocr":
        require(valid_lang(lang) and data is not None, "invalid OCR model")
        tools["tesseract"] = _tool("tesseract")
        hashes = {code: _sha256(data / (code + ".traineddata")) for code in lang.split("+")}
        return dict(
            name="Tesseract",
            version=tools["tesseract"]["version"],
            model=lang,
            sha256=digest(hashes),
            traineddata=hashes,
            tools=tools,
            settings=dict(
                oem=1,
                psm=6,
                dpi=150,
                image="pgm",
                filter=_FRAME,
                samples="750ms and min(4000ms,duration/4) from each end, unique",
            ),
        )
    info = json.loads(capture([*_WORKER, "--describe"], limit=1024, timeout=10))
    require(
        info["version"] == "5.1.1"
        and all(re.fullmatch("[0-9a-f]{64}", info[k]) for k in ("sha256", "decoder_sha256")),
        "invalid speech model",
    )
    return dict(
        name="PocketSphinx",
        version=info["version"],
        model="en-US",
        sha256=info["sha256"],
        decoder_sha256=info["decoder_sha256"],
        tools=tools,
        settings=dict(
            stream="a:0",
            channels=1,
            sample_rate=16000,
            format="s16le",
            samples="first and last 12000ms, whole if <=24000ms",
            vad="mode 0, 30ms",
            full_utt=True,
            lm="en-us.lm.bin",
            lexicon="cmudict-en-us.dict",
        ),
    )


def revalidate(engine: dict, data: Path | None = None) -> bool:
    """Re-read tool and model identities before publishing any derived matches."""
    try:
        if engine["name"] == "Tesseract":
            return engine == _engine("ocr", data, engine["model"])
        return engine["name"] == "PocketSphinx" and engine == _engine("speech")
    except _FAILURES:
        return False


def _stream(path, source):
    args = [
        "ffprobe",
        *_INPUT,
        "-probesize",
        "262144",
        "-analyzeduration",
        "500000",
        "-show_entries",
        "stream=index,codec_type:stream_disposition=attached_pic,still_image,timed_thumbnails",
        "-of",
        "json",
        str(path),
    ]
    streams = json.loads(capture(args, limit=512 * 1024, timeout=16))["streams"]
    require(
        isinstance(streams, list)
        and all(type(s["index"]) is int and s["index"] >= 0 for s in streams)
        and len({s["index"] for s in streams}) == len(streams),
        "invalid stream indices",
    )
    videos = [
        s
        for s in streams
        if s["codec_type"] == "video"
        and not probe._marked(s, "attached_pic", "still_image", "timed_thumbnails")
    ]
    if len(videos) != 1:
        return None
    if source == "ocr":
        return videos[0]["index"]
    return next((s["index"] for s in streams if s["codec_type"] == "audio"), None)


def _windows(source, duration):
    if source == "speech":
        return [(0, duration)] if duration <= 24000 else [(0, 12000), (duration - 12000, 12000)]
    offsets = (750, min(4000, duration // 4))
    times = {t for offset in offsets for t in (offset, duration - offset) if 0 <= t < duration}
    return [(t, 0) for t in sorted(times)]


def _sample(path, stream, start, length):
    args = [
        "ffmpeg",
        "-nostdin",
        "-xerror",
        *_INPUT,
        "-ss",
        f"{start / 1000:.3f}",
        *([] if length else ["-noaccurate_seek"]),
        "-i",
        str(path),
        "-map",
        f"0:{stream}",
        "-sn",
        "-dn",
    ]
    if length:
        args += ["-vn", "-t", f"{length / 1000:.3f}", "-ac", "1", "-ar", "16000", "-f", "s16le"]
        limit = length * 32
    else:
        args += ["-an", "-frames:v", "1", "-vf", _FRAME, "-c:v", "pgm", "-f", "image2pipe"]
        limit = 1920 * 1080 + 1024
    sample = capture([*args, "pipe:1"], limit=limit, timeout=20)
    require(sample and (not length or len(sample) % 2 == 0), "missing frame or invalid PCM")
    return sample


def _recognize(engine, data, sample):
    if engine["name"] == "Tesseract":
        args = [
            "tesseract",
            "stdin",
            "stdout",
            "--tessdata-dir",
            str(data.absolute()),
            "-l",
            engine["model"],
            "--oem",
            "1",
            "--psm",
            "6",
            "--dpi",
            "150",
        ]
        return capture(args, input_bytes=sample, limit=65536, timeout=20).decode()
    result = json.loads(capture(_WORKER, input_bytes=sample, limit=65536, timeout=40))
    require(
        all(result[k] == engine[k] for k in ("version", "sha256", "decoder_sha256")), "changed model"
    )
    return result["text"]


def _read(source, path, duration, data=None, lang=None):
    row = dict(
        source=source,
        status="unavailable",
        engine={},
        reason="",
        observations=[],
        sample_bytes=0,
        scopes=[],
    )
    if type(duration) is not int or duration <= 0:
        return dict(row, status="unsupported", reason="缺少可靠的视频时长")
    if source == "ocr" and not valid_lang(lang):
        return dict(row, status="unsupported", reason="OCR 语言代码无效")
    row["scopes"] = [f"片头、片尾灰度抽帧（{lang}）" if source == "ocr" else "第一音轨（仅美式英语）"]
    try:
        row["reason"] = (
            "缺少 FFmpeg、Tesseract 或指定语言模型"
            if source == "ocr"
            else "缺少 FFmpeg、PocketSphinx 5.1.1 或内置英文模型"
        )
        engine = row["engine"] = _engine(source, data, lang)
        row["reason"] = "无法核实本地媒体轨道"
        require(path.is_file() and not path.is_symlink(), "invalid source")
        stream = _stream(path.absolute(), source)
        if stream is None:
            return dict(row, status="unsupported", reason="缺少唯一普通视频轨或所需音轨")
        observations = []
        for start, length in _windows(source, duration):
            row["reason"] = "本地抽样失败、超时或超限"
            sample = _sample(path.absolute(), stream, start, length)
            row["reason"] = "本地识别失败、超时或超限"
            text = _recognize(engine, data, sample).strip()
            row["sample_bytes"] += len(sample)
            span = f"{start / 1000:.3f}"
            if length:
                span += f"–{(start + length) / 1000:.3f}"
            row["scopes"].append(span + " 秒")
            if text:
                observations.append(dict(at_ms=start, stream=stream, text=text))
        row["reason"] = "识别工具或模型发生变化，已丢弃线索"
        require(revalidate(engine, data), "changed engine")
        empty = "采样画面未识别到文字" if source == "ocr" else "采样区间未识别到英文语音"
        return dict(
            row,
            status="ok" if observations else "empty",
            observations=observations,
            reason="已完成本地识别" if observations else empty,
        )
    except _FAILURES:
        return row


def ocr(path: Path, duration_ms: int, data: Path, lang: str) -> dict:
    return _read("ocr", path, duration_ms, data, lang)


def speech(path: Path, duration_ms: int) -> dict:
    return _read("speech", path, duration_ms)
