"""Bounded text subtitle parsing and comparison. Dialogue never leaves the caller's memory."""

import codecs
import re
import statistics
import unicodedata

_MAX_BYTES = 8 * 1024 * 1024
_MAX_CUES = 20_000
_DAY = 86_400_000
_INVALID = "字幕格式不完整、时刻无效或超出分析范围"
_CLOCKS = {
    ".srt": re.compile(r"([0-9]{2}):([0-5][0-9]):([0-5][0-9]),([0-9]{3})"),
    ".vtt": re.compile(r"(?:([0-9]{2}):)?([0-5][0-9]):([0-5][0-9])\.([0-9]{3})"),
    ".ass": re.compile(r"([0-9]{1,2}):([0-5][0-9]):([0-5][0-9])\.([0-9]{2})"),
}
_HAN = re.compile(r"[\u3400-\u9fff]")
_MARKUP = re.compile(r"<[^<>\n]*>|\{\\[^{}\n]*\}|\\[Nnh]")


def _legacy_chinese(text):
    # Shift-JIS can decode to rare Han characters in GB18030. Require a majority
    # of the Han text to fall in GB2312's common character rows before guessing.
    han = common = 0
    for match in _HAN.finditer(text):
        han += 1
        common += b"\xb0\xa1" <= match[0].encode("gb2312", "ignore") <= b"\xd7\xf9"
    return han >= 4 and common * 2 > han and not re.search(r"[\ue000-\uf8ff]", text)


def _decode(data):
    try:
        for marker, encoding in (
            (codecs.BOM_UTF8, "utf-8-sig"),
            (codecs.BOM_UTF16_LE, "utf-16-le"),
            (codecs.BOM_UTF16_BE, "utf-16-be"),
        ):
            if data.startswith(marker):
                return encoding, data[len(marker) :].decode(encoding)
        try:
            return "utf-8", data.decode("utf-8")
        except UnicodeDecodeError:
            # A legacy byte sequence decoding successfully is weak evidence by itself.
            text = data.decode("gb18030")
            if text.encode("gb18030") == data and _legacy_chinese(text):
                return "gb18030", text
    except UnicodeError:
        pass
    raise ValueError("字幕编码无法可靠识别")


def _millis(raw, fmt):
    match = _CLOCKS[fmt].fullmatch(raw.strip())
    if not match:
        raise ValueError(_INVALID)
    h, m, s, fraction = match.groups("0")
    return (int(h) * 3600 + int(m) * 60 + int(s)) * 1000 + int(fraction.ljust(3, "0"))


def _blocks(text, fmt):
    blocks = iter(re.split(r"\n[ \t]*\n(?:[ \t]*\n)*", text.strip("\n")))
    if fmt == ".vtt":
        header = next(blocks)
        if (
            not re.match(r"WEBVTT(?:[ \t\n]|$)", header)
            or "-->" in header
            or "X-TIMESTAMP-MAP" in header.upper()
        ):
            raise ValueError(_INVALID)
    for block in blocks:
        lines = block.split("\n")
        if fmt == ".vtt" and re.match(r"(?:NOTE(?:[ \t]|$)|STYLE$|REGION$)", lines[0]):
            if "-->" in block:
                raise ValueError(_INVALID)
            continue
        if fmt == ".srt":
            if not re.fullmatch(r"[0-9]{1,9}", lines.pop(0).strip()):
                raise ValueError(_INVALID)
        elif "-->" not in lines[0]:
            lines.pop(0)  # WebVTT cue identifier
        if len(lines) < 2:
            raise ValueError(_INVALID)
        start, _, end = lines.pop(0).partition("-->")
        if fmt == ".vtt":
            parts = end.split()
            if not parts or any(
                not re.fullmatch(r"(?:vertical|line|position|size|align|region):\S+", s)
                for s in parts[1:]
            ):
                raise ValueError(_INVALID)
            end = parts[0]
        yield _millis(start, fmt), _millis(end, fmt), "\n".join(lines)


def _events(text):
    active = False
    fields = []
    for raw in text.split("\n"):
        line = raw.strip()
        if line.startswith("["):
            active = line.casefold() == "[events]"
            fields = []
        if not active or not line or line.startswith((";", "[")):
            continue
        key, _, value = line.partition(":")
        key = key.casefold()
        if key == "format":
            fields = [field.strip().casefold() for field in value.split(",")]
            if (
                fields[-1] != "text"
                or len(set(fields)) != len(fields)
                or not {"start", "end"} <= set(fields)
            ):
                raise ValueError(_INVALID)
        elif key == "dialogue" and fields:
            values = value.split(",", len(fields) - 1)
            if len(values) != len(fields):
                raise ValueError(_INVALID)
            row = dict(zip(fields, values, strict=True))
            yield _millis(row["start"], ".ass"), _millis(row["end"], ".ass"), row["text"]
        elif key != "comment":
            raise ValueError(_INVALID)


def _validate(cues):
    previous = -1
    if not 0 < len(cues) <= _MAX_CUES:
        raise ValueError(_INVALID)
    for start, end, text in cues:
        if (
            type(start) is not int
            or type(end) is not int
            or not 0 <= start < end < _DAY
            or start < previous
            or not isinstance(text, str)
            or not _MARKUP.sub("", text).strip()
            or "-->" in text
            or re.search(r"\n[ \t]*\n|[\x00-\x08\x0b-\x1f\x7f-\x9f\ufffd]", text)
        ):
            raise ValueError(_INVALID)
        previous = start


def parse(data: bytes, suffix: str):
    """Return the detected encoding and every cue or reject the entire file."""
    fmt = suffix.lower()
    if not 0 < len(data) <= _MAX_BYTES or fmt not in (".srt", ".vtt", ".ass", ".ssa"):
        raise ValueError(_INVALID)
    encoding, text = _decode(data)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    cues = []
    for cue in _events(text) if fmt in (".ass", ".ssa") else _blocks(text, fmt):
        if len(cues) == _MAX_CUES:
            raise ValueError(_INVALID)
        cues.append(cue)
    _validate(cues)
    return encoding, cues


def _stamp(ms):
    hours, rest = divmod(ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, fraction = divmod(rest, 1000)
    return f"{hours:02}:{minutes:02}:{seconds:02},{fraction:03}"


def render_srt(cues, offset_ms: int, duration_ms: int) -> bytes:
    """Render a separate UTF-8 document. Never clip, drop or reorder cues."""
    if type(offset_ms) is not int or type(duration_ms) is not int or duration_ms <= 0:
        raise ValueError(_INVALID)
    _validate(cues)
    result = []
    for i, (start, end, text) in enumerate(cues, 1):
        start, end = start + offset_ms, end + offset_ms
        if start < 0 or end > duration_ms or end >= _DAY:
            raise ValueError("校正后的字幕超出视频范围")
        result.append(f"{i}\n{_stamp(start)} --> {_stamp(end)}\n{text}\n")
    return "\n".join(result).encode("utf-8")


def _unique(cues):
    unique = {}
    for start, end, text in cues:
        plain = unicodedata.normalize("NFKC", _MARKUP.sub(" ", text)).casefold()
        key = "".join(c for c in plain if c.isalnum())
        if len(key) < 4 or (len(key) < 8 and not _HAN.search(key)) or key.isdecimal():
            continue
        unique[key] = None if key in unique else (start, end)
    return unique


def _covered(times, cues):
    """Require strictly ordered matches spanning the beginning, middle and end."""
    if times[-1] - times[0] < 60_000 or any(x >= y for x, y in zip(times, times[1:])):
        return False
    first, last = cues[0][0], cues[-1][0]
    span = last - first
    return (times[-1] - times[0]) * 10 >= span * 7 and any(
        span <= (t - first) * 3 <= span * 2 for t in times
    )


def _step(offsets):
    # At least two stable anchors on each side distinguish a cut from a single bad cue.
    return any(
        abs(c - b) >= 1000 and abs(b - a) <= 200 and abs(d - c) <= 200
        for a, b, c, d in zip(offsets, offsets[1:], offsets[2:], offsets[3:])
    )


def compare(external, embedded):
    """Compare one compatible pair. Signed offsets add to the external timestamps."""
    result = dict(
        status="insufficient",
        reason="唯一对白锚点不足、跨度过短或未按顺序覆盖前中后段",
        anchors=0,
        offset_ms=0,
        first_ms=0,
        last_ms=0,
        drift_ms=0,
        residual_ms=0,
        sample=[],
    )
    try:
        _validate(external)
        _validate(embedded)
    except ValueError:
        return result
    reference = _unique(embedded)
    pairs = [
        (cue, reference[key]) for key, cue in _unique(external).items() if cue and reference.get(key)
    ]
    result["anchors"] = len(pairs)
    if len(pairs) < 6 or len(pairs) * 10 < max(len(external), len(embedded)) * 7:
        return result
    times = [a[0] for a, _ in pairs]
    if not _covered(times, external) or not _covered([b[0] for _, b in pairs], embedded):
        return result

    offsets = [b[0] - a[0] for a, b in pairs]
    offset = round(statistics.median(offsets))
    points = [(x, y - x) for a, b in pairs for x, y in zip(a, b, strict=True)]
    residual = max(abs(delta - offset) for _, delta in points)
    midpoint = (external[0][0] + external[-1][0]) / 2
    middle = min(range(len(times)), key=lambda i: abs(times[i] - midpoint))
    result.update(
        first_ms=times[0],
        last_ms=times[-1],
        offset_ms=offset,
        residual_ms=residual,
        sample=[dict(start_ms=times[i], offset_ms=offsets[i]) for i in (0, middle, -1)],
    )
    if residual <= 200:
        if abs(offset) <= 200:
            return dict(result, status="aligned", reason="多段唯一对白与内封轨时刻一致")
        return dict(result, status="fixed_offset", reason="多段唯一对白的起止时刻呈固定偏移")

    # Fit start offsets and check every start *and* end against the same transform.
    slope, intercept = statistics.linear_regression(times, offsets)
    drift = slope * (times[-1] - times[0])
    error = max(abs(delta - (intercept + slope * t)) for t, delta in points)
    if abs(drift) >= 1000 and error <= 200:
        return dict(
            result,
            status="drift",
            reason="偏移随时间线性变化，不能统一平移",
            drift_ms=round(drift),
            residual_ms=round(error),
        )
    if _step(offsets):
        return dict(result, status="different_cut", reason="多段对白间存在偏移突变，疑似不同剪辑")
    return dict(result, reason="起止时刻偏差不一致，无法可靠区分漂移、剪辑或异常字幕")
