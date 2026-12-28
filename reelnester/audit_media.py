"""Read headers without caching and decode only explicitly requested archive files."""

import os
import re
import selectors
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

from . import filematch, layout, probe
from .audit_types import finding

_UNSUPPORTED = (
    b"not on whitelist",
    b"unknown decoder",
    b"decoder not found",
    b"no decoder",
    b"unsupported codec",
    b"not supported",
    b"unrecognized option",
    b"option not found",
)
_EARLY_END = (b"file ended prematurely", b"partial file")
_OVERLAP = max(map(len, _UNSUPPORTED + _EARLY_END))
_BUFFER = 64 * 1024
_UNREADABLE = (
    b"invalid data found when processing input",
    b"ebml header parsing failed",
    b"moov atom not found",
    b"file ended prematurely",
    b"permission denied",
    b"operation not permitted",
    b"input/output error",
)
_LABEL = re.compile(r"(?i)(?<![a-z0-9])(720p|1080p|2160p)(?![a-z0-9])")
_CHANGED = ("changed", "文件或镜像与清单不一致，已丢弃本次测量")


def _diagnostic(stderr, video):
    # A path can itself contain a diagnostic phrase. Never store the raw tool output.
    return (stderr or b"").replace(os.fsencode(video), b"").strip().lower()


def _read(video):
    try:
        data = probe.read_info(video)
    except subprocess.CalledProcessError as exc:
        error = _diagnostic(exc.stderr, video)
        if (
            exc.returncode > 0
            and not any(tag in error for tag in _UNSUPPORTED)
            and any(tag in error for tag in _UNREADABLE)
        ):
            return {}, ("unreadable", "ffprobe 无法读取视频容器或访问被拒绝")
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, OverflowError, AttributeError):
        pass
    else:
        if isinstance(data, dict) and all(
            type(data.get(k)) is int and data[k] >= 0 for k in ("width", "height", "seconds")
        ):
            return data, None
    return {}, ("probe_unavailable", "ffprobe 不可用、超时或未返回有效视频头")


def _compare(path, headers, expected):
    seconds = headers["seconds"]
    if type(expected) is int and expected > 0:
        if not seconds:
            yield "probe_unavailable", "缺少有效文件头时长，无法与参考片长比较"
        elif seconds * 5 < expected * 4:
            yield "suspected_truncation", f"文件头时长 {seconds} 秒，不足参考片长 {expected} 秒的 80%"
    labels = set(_LABEL.findall(Path(path).stem.lower()))
    if not labels:
        return
    width, height = headers["width"], headers["height"]
    if len(labels) > 1 or not width or not height:
        yield "resolution_unknown", "文件名清晰度标记不唯一或视频尺寸缺失"
        return
    # The organizer accepts letterboxed frames cropped to the original width.
    measured = layout._resolution(SimpleNamespace(path=path, stream=headers))
    label = labels.pop()
    if measured != label:
        yield "wrong_resolution", f"文件名标记 {label}，实测视频尺寸 {width}×{height}"


def _run_decoder(args, video, *, timeout):
    """Drain both pipes concurrently, retaining a progress tail and diagnostic categories only."""
    deadline = time.monotonic() + timeout
    path = os.fsencode(video)
    pending = b""
    progress = bytearray()
    errors = set()
    with (
        selectors.DefaultSelector() as pipes,
        subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as proc,
    ):
        try:
            pipes.register(proc.stdout, selectors.EVENT_READ)
            pipes.register(proc.stderr, selectors.EVENT_READ)
            while pipes.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(args, timeout)
                for key, _ in pipes.select(remaining):
                    chunk = os.read(key.fd, _BUFFER)
                    if not chunk:
                        pipes.unregister(key.fileobj)
                    if key.fileobj is proc.stdout:
                        progress.extend(chunk)
                        del progress[:-_BUFFER]
                        continue

                    # A filename or diagnostic can span reads. Defer a possible partial
                    # path and overlap the scan by one phrase, flushing both at EOF.
                    data = (pending + chunk).replace(path, b"")
                    end = max(0, len(data) - len(path)) if chunk else len(data)
                    pending = data[max(0, end - _OVERLAP) :]
                    text = data[:end].lower()
                    if any(tag in text for tag in _UNSUPPORTED):
                        errors.add("decode_unavailable")
                    elif any(tag in text for tag in _EARLY_END):
                        errors.add("suspected_truncation")
                    elif text.strip():
                        errors.add("decode_error")
            code = proc.wait(timeout=max(0, deadline - time.monotonic()))
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    return code, bytes(progress), errors


def _decode(video, check):
    args = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-v",
        "error",
        "-nostats",
        "-progress",
        "pipe:1",
        "-xerror",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        probe.FORMATS,
        "-threads",
        "2",
        "-i",
        str(video),
        "-map",
        "0:V:0",
        "-map",
        "0:a?",
        "-f",
        "null",
        "-",
    ]
    try:
        code, output, errors = _run_decoder(args, video, timeout=3600)
    except (OSError, subprocess.SubprocessError):
        return "decode_unavailable", "FFmpeg 不可用或深度解码超时"

    # Even with -xerror a damaged Matroska stream may produce progress=end and exit 0.
    final = output.rsplit(b"progress=continue", 1)[-1]
    progress = dict(line.split(b"=", 1) for line in final.splitlines() if b"=" in line)
    for key, name in ((b"frame", "frames"), (b"out_time_us", "decoded_seconds")):
        value = progress.get(key, b"").strip()
        if value.isdigit() and len(value) <= 18:
            check[name] = int(value) if key == b"frame" else round(int(value) / 1_000_000, 3)
    if code < 0 or "decode_unavailable" in errors:
        return "decode_unavailable", "解码进程中断或工具不支持该格式、参数或编码"
    if "suspected_truncation" in errors:
        return "suspected_truncation", "FFmpeg 在解码时报告文件提前结束"
    if code or errors:
        return "decode_error", "FFmpeg 报告视频或音轨解码错误"
    if check.get("frames") == 0:
        return "decode_error", "未解出任何视频帧"
    if progress.get(b"progress") != b"end" or "frames" not in check or not check.get("decoded_seconds"):
        return "decode_unavailable", "未取得完整的解码帧数和时间进度"
    declared = check["headers"].get("seconds", 0)
    actual = check["decoded_seconds"]
    # Allow rounded container duration, small audio tails and timestamp offsets.
    if declared - actual > max(1, declared * 0.05):
        return "suspected_truncation", f"解码至 {actual} 秒，明显短于文件头声明的 {declared} 秒"
    return None


def _observe(path, row, root, native, requested, expected):
    check = dict(headers={}, deep="unavailable" if requested else "not_requested")
    if root is None:
        if row.get("size") == 0:
            return check, [("unreadable", "清单记录为零字节文件")]
        notes = [("probe_unavailable", "未配置可读取的本地镜像")]
        if requested:
            notes.append(("decode_unavailable", "没有本地镜像，未执行深度解码"))
        return check, notes
    try:
        before = filematch.identity(root, path, row, native=native)
    except (ValueError, FileNotFoundError):
        return check, [_CHANGED]
    except OSError:
        return check, [("unreadable", "无法访问清单中的文件")]
    if not before[2]:
        return check, [("unreadable", "实测文件为零字节")]

    video = root / path
    headers, error = _read(video)
    check["headers"] = headers
    notes = [error] if error else list(_compare(path, headers, expected))
    try:
        if filematch.identity(root, path, row, native=native) != before:
            raise ValueError("changed during probe")
        if requested and (not error or error[0] != "unreadable"):
            result = _decode(video, check)
            if filematch.identity(root, path, row, native=native) != before:
                raise ValueError("changed during decode")
            if result:
                notes.append(result)
                check["deep"] = "unavailable" if result[0] == "decode_unavailable" else "failed"
            else:
                check["deep"] = "decoded"
    except (OSError, ValueError):
        return dict(headers={}, deep="unavailable" if requested else "not_requested"), [_CHANGED]
    return check, notes


def inspect(rows, paths, root, *, native, deep, expected):
    """Return serializable per-path evidence without retaining decoder diagnostics."""
    issues, checks = [], {}
    for path in sorted(set(paths)):
        check, notes = _observe(path, rows[path], root, native, path in deep, expected.get(path))
        evidence = {}
        for code, text in notes:
            evidence.setdefault(code, []).append(text)
        observed = [finding(code, path, *lines) for code, lines in evidence.items()]
        issues.extend(observed)
        status = min(observed, key=lambda item: item["risk"])["code"] if observed else "ok"
        check["status"] = "unavailable" if status.endswith("_unavailable") else status
        if notes:
            check["reason"] = "。".join(text for _, text in notes)
        else:
            check["reason"] = "已核对文件头" + ("并完成解码" if path in deep else "，未请求深度解码")
        checks[path] = check
    return issues, checks
