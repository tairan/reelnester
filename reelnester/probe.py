"""Optional Mac or local ffprobe adapter, with a per-snapshot identity key."""

import hashlib
import json
import math
import re
import stat
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .io import read, write
from .tree import digest

FORMATS = "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpegts,mpeg,asf,rm,flv"
_LIGHT = "format=duration:stream=codec_type,width,height,codec_name:stream_disposition=attached_pic"
_QUALITY = (
    "format=duration,bit_rate"
    ":stream=codec_type,width,height,codec_name,bit_rate,bits_per_raw_sample,pix_fmt,color_transfer,channels"
    ":stream_tags=language,BPS,BPS-eng"
    ":stream_disposition=default,attached_pic,still_image,timed_thumbnails,comment,disabled,dependent,metadata,"
    "descriptions,visual_impaired,clean_effects"
    ":stream_side_data=side_data_type"
)


def _marked(stream, *flags):
    disposition = stream.get("disposition") or {}
    return any(disposition.get(key) in (1, "1") for key in flags)


def clean_info(data):
    video = next(
        (
            s
            for s in data.get("streams", [])
            if s.get("codec_type") == "video" and s.get("width") and not _marked(s, "attached_pic")
        ),
        None,
    )
    if not video:
        return {}
    return {
        "seconds": round(float(data.get("format", {}).get("duration") or 0)),
        "codec": video.get("codec_name", ""),
        "height": int(video.get("height") or 0),
        "width": int(video.get("width") or 0),
    }


def _positive(value):
    """ffprobe emits both JSON numbers and decimal strings, sometimes N/A."""
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,18}", value):
        value = int(value)
    return value if type(value) is int and value > 0 else 0


def _codec(stream):
    value = stream.get("codec_name")
    if isinstance(value, str) and re.fullmatch(r"[a-z0-9_]{1,48}", value) and value != "unknown":
        return value
    return ""


def _language(stream):
    value = (stream.get("tags") or {}).get("language")
    return value.lower() if isinstance(value, str) and re.fullmatch(r"[A-Za-z]{2,3}", value) else "und"


def _stream_rate(stream, total):
    rate = _positive(stream.get("bit_rate"))
    if rate:
        return rate
    # A remux can leave inconsistent Matroska track statistics. Do not substitute the total.
    tags = stream.get("tags") or {}
    rates = {_positive(tags.get(key)) for key in ("BPS", "BPS-eng")} - {0}
    rate = rates.pop() if len(rates) == 1 else 0
    return 0 if total and rate > total else rate


def _depth(video):
    bits = _positive(video.get("bits_per_raw_sample"))
    if 8 <= bits <= 16:
        return bits
    fmt = video.get("pix_fmt") or ""
    if match := re.fullmatch(r"(?:(?:yuva?\d{3}|gbra?)p|p[024])0?(9|10|12|14|16)(?:le|be)", fmt):
        return int(match[1])
    return 8 if re.fullmatch(r"yuv[aj]?\d{3}p|nv12|nv21|rgb24|bgr24|gbrp", fmt) else 0


def _range(video):
    types = [item.get("side_data_type", "").lower() for item in video.get("side_data_list", [])]
    if any("dovi" in t or "dolby vision" in t for t in types):
        return "DV"
    if any("hdr10+" in t or "2094-40" in t for t in types):
        return "HDR10+"
    # A high bit depth alone does not identify HDR or a particular mastering format.
    transfer = video.get("color_transfer")
    if transfer in ("bt709", "smpte170m", "gamma22", "gamma28", "iec61966-2-1"):
        return "SDR"
    return {"smpte2084": "PQ", "arib-std-b67": "HLG"}.get(transfer, "")


def clean_quality(data):
    """Keep only measurable stream properties. Ambiguous main pictures cannot be ranked."""
    if not isinstance(data, dict) or not isinstance(data.get("format"), dict):
        return {}
    streams = data.get("streams")
    if not isinstance(streams, list) or not all(isinstance(s, dict) for s in streams):
        return {}
    videos = [
        s
        for s in streams
        if s.get("codec_type") == "video"
        and not _marked(s, "attached_pic", "still_image", "timed_thumbnails")
    ]
    if len(videos) != 1:
        videos = [s for s in videos if _marked(s, "default")]
    if len(videos) != 1:
        return {}
    video = videos[0]
    container = data["format"]
    if isinstance(container.get("duration"), bool):
        return {}
    try:
        duration = float(container.get("duration"))
    except (TypeError, ValueError, OverflowError):
        return {}
    codec = _codec(video)
    width, height = _positive(video.get("width")), _positive(video.get("height"))
    if not (codec and width and height and math.isfinite(duration) and round(duration) > 0):
        return {}
    total = _positive(container.get("bit_rate"))
    audio, subtitles = [], []
    for s in streams:
        if s.get("codec_type") == "subtitle":
            subtitles.append(_language(s))
        if s.get("codec_type") != "audio" or _marked(
            s,
            "comment",
            "disabled",
            "dependent",
            "metadata",
            "descriptions",
            "visual_impaired",
            "clean_effects",
        ):
            continue
        channels = _positive(s.get("channels"))
        audio_codec = _codec(s)
        if audio_codec and channels:
            audio.append(
                dict(
                    codec=audio_codec,
                    channels=channels,
                    language=_language(s),
                    bitrate=_stream_rate(s, total),
                )
            )
    return dict(
        seconds=round(duration),
        width=width,
        height=height,
        codec=codec,
        bit_depth=_depth(video),
        hdr=_range(video),
        video_bitrate=_stream_rate(video, total),
        bitrate=total,
        audio=audio,
        subtitles=subtitles,
    )


def _inspect(path, entries):
    args = [
        "ffprobe",
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        FORMATS,
        "-probesize",
        "262144",
        "-analyzeduration",
        "500000",
        "-show_entries",
        entries,
        "-of",
        "json",
        str(path),
    ]
    proc = subprocess.run(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
        timeout=16,
    )
    return json.loads(proc.stdout)


def read_info(path):
    return clean_info(_inspect(path, _LIGHT))


def read_sample_info(path):
    """Sampling uses 0:V:0 and 0:a:0, independently of default-stream ranking."""
    data = _inspect(path, _LIGHT)
    audio = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), {})
    return dict(clean_info(data), audio=_codec(audio))


def read_quality(path):
    return clean_quality(_inspect(path, _QUALITY))


def picture_stream(path, expected):
    """Confirm that the sampled first stream is the only primary video from the preview."""
    extra = ":stream=sample_aspect_ratio,color_range:stream_side_data=rotation"
    data = _inspect(path, _QUALITY + extra)
    videos = [
        stream
        for stream in data["streams"]
        if stream.get("codec_type") == "video"
        and not _marked(stream, "attached_pic", "still_image", "timed_thumbnails")
    ]
    if len(videos) != 1:
        return dict(error="主视频流不唯一，无法核实音画与画质检查使用同一轨道")
    if clean_quality(data) != expected:
        return dict(error="当前媒体技术参数与冻结预览不一致")
    video = videos[0]
    if video.get("sample_aspect_ratio") not in (None, "1:1", "N/A") or any(
        item.get("rotation") for item in video.get("side_data_list", [])
    ):
        return dict(error="无法直接对齐非方形像素或旋转画面")
    return dict(transfer=video.get("color_transfer"), range=video.get("color_range"))


def _cached(path, quality):
    if path.is_symlink() or not path.is_file():
        return None
    try:
        data = read(path)
        if not isinstance(data, dict):
            return None
        if quality:
            # Bind the complete normalized record to this file identity and schema.
            value = data.get("value")
            if isinstance(value, dict) and data.get("fingerprint") == digest((path.name, value)):
                return value
        elif all(
            type(data.get(k, 0)) is int and data.get(k, 0) >= 0 for k in ("width", "height", "seconds")
        ) and isinstance(data.get("codec", ""), str):
            return data
    except (ValueError, OSError):
        pass
    return None


def _matches(st, row, native):
    if not stat.S_ISREG(st.st_mode) or st.st_size != row["size"]:
        return False
    if native:
        return st.st_ino == row.get("inode", st.st_ino) and st.st_mtime_ns == row["mtime"]
    # SMB reports 100 ns timestamps and a different inode namespace.
    return st.st_mtime_ns // 100 == row["mtime"] // 100


def _cache_path(folder, key, quality):
    prefix = "quality-v1-" if quality else ""
    return folder / (prefix + hashlib.sha256(json.dumps(key).encode()).hexdigest() + ".json")


def _probe_identity(st, native):
    stamp = (st.st_ino, st.st_size, st.st_mtime_ns)
    return (st.st_dev, *stamp, st.st_ctime_ns) if native else stamp


def _measure_one(p, row, root, folder, native, quality):
    relative = Path(p)
    if ".." in relative.parts or relative.is_absolute() or row.get("kind", "file") != "file":
        return {}
    if row.get("change") == "system" or "size" not in row or "mtime" not in row:
        return {}
    mirror_key = (str(root), p, row.get("inode"), row["size"], row["mtime"])
    try:
        if folder.is_symlink():
            return {}
        if not native and not quality:
            # A brief mirror lookup still works with the mount offline.
            cached = _cached(_cache_path(folder, mirror_key, quality), quality)
            if cached is not None:
                return cached
        video = root / relative
        if video.is_symlink() or not video.resolve().is_relative_to(root.resolve()):
            return {}
        if quality and any((root / parent).is_symlink() for parent in relative.parents):
            return {}
        st = video.stat()
        if not _matches(st, row, native):
            return {}
        identity = _probe_identity(st, native)
        # A local edit can restore size and mtime on the original inode.
        key = ("native", str(root), p, *identity) if native else mirror_key
        path = _cache_path(folder, key, quality)
        if path.is_symlink():
            return {}
        if native or quality:
            cached = _cached(path, quality)
            if cached is not None:
                return cached
        data = read_quality(video) if quality else read_info(video)
        if identity != _probe_identity(video.stat(), native):
            return {}
        if data:
            record = dict(value=data, fingerprint=digest((path.name, data))) if quality else data
            write(path, record)
        return data
    except (OSError, ValueError, TypeError, AttributeError, OverflowError, subprocess.SubprocessError):
        return {}


def probe(p, row, root: Path, folder: Path, *, native=True):
    return _measure_one(p, row, root, folder, native, False)


def measure(rows, paths, root, folder, *, native=True):
    paths = tuple(paths)

    def read_one(path):
        return probe(path, rows[path], root, folder, native=native)

    with ThreadPoolExecutor(2) as pool:
        return dict(zip(paths, pool.map(read_one, paths), strict=True))


def measure_quality(rows, paths, root, folder, *, native=True):
    """Measure only the supplied duplicate candidates, including previously archived files."""
    paths = tuple(dict.fromkeys(paths))

    def read_one(path):
        return _measure_one(path, rows.get(path, {}), root, folder, native, True)

    with ThreadPoolExecutor(2) as pool:
        return dict(zip(paths, pool.map(read_one, paths), strict=True))
