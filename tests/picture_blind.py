"""Independent, opt-in paired trial. No network, user library, credentials or apply step."""

import argparse
import hashlib
import json
import os
import platform
import random
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from reelnester.io import read, write, write_text
from reelnester.providers import cache_name
from tests.benchmark import interval, rate

VERSION = "picture-blind-1"
SEED = 8027301
SECONDS = 36
LAYERS = ("原生", "放大", "重编码", "HDR", "音轨", "负例")
# Reference = the lossless moving original. Labels follow the edits, never candidate output.
# None for both sides means a picture comparison must abstain.
EDITS = (
    ("原生", "soft", "原生对同尺寸高斯模糊 σ=1.3"),
    ("原生", "smear", "原生对同尺寸高斯模糊 σ=2.4"),
    ("原生", "box", "原生对半径 2 的盒式模糊"),
    ("原生", "small", "原生对面积缩小至 160×90"),
    ("放大", "linear", "96×54 双线性放大至 640×360"),
    ("放大", "cubic", "160×90 双三次放大至 640×360"),
    ("放大", "lanczos", "128×72 Lanczos 放大至 480×270"),
    ("放大", "nearest", "80×46 最近邻放大至 480×270"),
    ("重编码", "qp36", "H.264 固定量化参数 36"),
    ("重编码", "qp43", "H.264 固定量化参数 43"),
    ("重编码", "qp49", "H.264 固定量化参数 49"),
    ("重编码", "twice", "H.264 两次量化，参数依次为 43、36"),
    ("HDR", "pq", "同为 10 bit PQ，原生对同尺寸高斯模糊 σ=2"),
    ("HDR", "cross", "SDR 与 10 bit PQ，跨传递函数"),
    ("HDR", "hlg", "10 bit PQ 与 10 bit HLG，缺少可比映射"),
    ("音轨", "extra", "同源首轨，模糊版增加一条独立音轨"),
    ("音轨", "pcm", "同源 FLAC 对 PCM，PCM 版缩小后放大"),
    ("音轨", "tie", "画面相同，仅增加一条独立音轨"),
    ("音轨", "dub", "有声首轨完全替换，画面有模糊差异，无法确认音画对齐"),
    ("负例", "black", "全黑画面，有声"),
    ("负例", "still", "静止纹理，有声"),
    ("负例", "mute", "运动画面，静音"),
    ("负例", "intro", "移除片头 3 秒"),
    ("负例", "cut", "明确标记导演剪辑，删去中间 3 秒"),
)
ABSTAIN = {"cross", "hlg", "tie", "dub", "black", "still", "mute", "intro", "cut"}


@dataclass(frozen=True)
class Case:
    name: str
    seed: int
    layer: str
    edit: str
    truth: str
    original: str

    @property
    def expected(self):
        return None if self.edit in ABSTAIN else self.original

    def path(self, side):
        suffix = ".Directors.Cut" if self.edit == "cut" and side != self.original else ""
        return f"_Incoming/{side}/{self.name}.2023{suffix}.mkv"


def cases():
    rng = random.Random(SEED)
    order = list(EDITS)
    rng.shuffle(order)
    return [
        Case(f"Zelvana{chr(97 + i)}", rng.randrange(100000, 999999), *edit, rng.choice("AB"))
        for i, edit in enumerate(order)
    ]


def chart(case, base):
    """Pan over a unique two-scale pattern. No frames or sound from the development suite."""
    rng = random.Random(case.seed)
    size = rng.randrange(14, 33)
    tile = [[rng.randrange(50, 205) for _ in range(640 // size + 1)] for _ in range(360 // size + 1)]
    a, b, c = rng.randrange(1, 8), rng.randrange(1, 8), rng.randrange(3, 10)
    pixels = bytearray()
    for y in range(360):
        for x in range(640):
            twill = ((x * a + y * b) // c + (y * a - x * b) // (c + 3)) % 2
            pixels.append(tile[y // size][x // size] + 27 * (2 * twill - 1))
    (base / "pan.pgm").write_bytes(b"P5\n640 360\n255\n" + pixels)
    for track in range(2):
        # Two independent, non-musical soundtracks with changing 50 ms energy.
        waves = bytearray()
        for _ in range(SECONDS * 20):
            level = rng.choice((9, 24, 58, 81, 116))
            waves.extend(rng.randint(128 - level, 128 + level) for _ in range(400))
        (base / f"{track}.u8").write_bytes(waves)
    x = f"160+158*sin(t*0.{rng.randrange(17, 45)})"
    y = f"90+88*cos(t*0.{rng.randrange(17, 45)})"
    if case.edit == "still":
        x = y = "24"
    crop = f"crop=320:180:{x}:{y}"
    if case.edit == "black":
        crop += ",drawbox=color=black:t=fill"
    return crop


def ffmpeg(base, output, inputs, filters, *, qp=0, audio="flac", transfer="bt709"):
    hdr = transfer != "bt709"
    fmt = "yuv420p10le" if hdr else "yuv420p"
    primaries = "bt2020" if hdr else "bt709"
    matrix = "bt2020nc" if hdr else "bt709"
    params = f"setparams=color_primaries={primaries}:color_trc={transfer}:colorspace={matrix}"
    sound = ["-frame_size:a", "400"] if audio == "flac" else ["-af", "asetnsamples=n=400"]
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-n",
            "-filter_threads",
            "1",
            "-threads",
            "1",
            *inputs,
            "-vf",
            f"{filters},format={fmt},{params}",
            "-colorspace",
            matrix,
            "-t",
            str(SECONDS),
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-g",
            "24",
            "-qp",
            str(qp),
            "-c:a",
            audio,
            *sound,
            "-threads",
            "1",
            "-map_metadata",
            "-1",
            "-fflags",
            "+bitexact",
            output,
        ],
        cwd=base,
        check=True,
        timeout=90,
    )


def generate(case, base):
    crop = chart(case, base)
    edit = case.edit
    transfer = "smpte2084" if edit in ("pq", "hlg") else "bt709"
    raw = ["-f", "u8", "-ar", "8000", "-ac", "1", "-i"]
    source = ["-loop", "1", "-framerate", "12", "-i", "pan.pgm", *raw, "0.u8"]
    if edit == "mute":
        source.extend(["-af", "volume=0"])
    ffmpeg(base, "master.mkv", source, crop, transfer=transfer)
    inputs = ["-i", "master.mkv"]
    if edit in ("extra", "tie", "dub"):
        inputs.extend([*raw, "1.u8", "-map", "0:v"])
        if edit != "dub":
            inputs.extend(["-map", "0:a"])
        inputs.extend(["-map", "1:a"])
    if edit == "intro":
        inputs.extend(["-ss", "3"])
    if edit == "twice":
        ffmpeg(base, "middle.mkv", inputs, "null", qp=43)
        inputs = ["-i", "middle.mkv"]
    if edit == "cut":
        inputs.extend(["-af", "aselect='not(between(t,16,18.999))',asetpts=N/SR/TB"])
    filt = {
        "soft": "gblur=sigma=1.3",
        "smear": "gblur=sigma=2.4",
        "box": "boxblur=2:1",
        "small": "scale=160:90:flags=area",
        "linear": "scale=96:54:flags=area,scale=640:360:flags=bilinear",
        "cubic": "scale=160:90:flags=area,scale=640:360:flags=bicubic",
        "lanczos": "scale=128:72:flags=area,scale=480:270:flags=lanczos",
        "nearest": "scale=80:46:flags=area,scale=480:270:flags=neighbor",
        "pcm": "scale=160:90:flags=area,scale=320:180:flags=bilinear",
        "cut": "select='not(between(n,192,227))',setpts=N/12/TB",
        **dict.fromkeys(("pq", "extra", "dub", "still", "mute"), "gblur=sigma=2"),
    }.get(edit, "null")
    qp = int(edit[2:]) if edit.startswith("qp") else {"twice": 36, "black": 32}.get(edit, 0)
    transfer = {"cross": "smpte2084", "hlg": "arib-std-b67"}.get(edit, transfer)
    ffmpeg(
        base,
        "other.mkv",
        inputs,
        filt,
        qp=qp,
        audio="pcm_s16le" if edit == "pcm" else "flac",
        transfer=transfer,
    )
    for side in "AB":
        target = base / "library" / case.path(side)
        target.parent.mkdir(parents=True)
        shutil.copyfile(base / ("master.mkv" if side == case.original else "other.mkv"), target)
    for filename in ("pan.pgm", "0.u8", "1.u8", "master.mkv", "middle.mkv", "other.mkv"):
        (base / filename).unlink(missing_ok=True)


def configure(case, base):
    config = base / "run.toml"
    config.write_text(
        'root = "library"\nstate = "state"\nweb = false\nbest_version = true\ncompare_content = true\n',
        encoding="utf-8",
    )
    title = dict(name=case.name, original=case.name, id=case.seed, kind="movie", year="2023")
    detail = dict(
        title, aliases=[case.name], en=case.name, imdb="", language="en", seasons={}, runtime=1
    )
    for key, value in (
        (("search", "movie", case.name, "2023", 1), dict(pages=1, items=[title])),
        (("detail", "movie", case.seed), detail),
    ):
        write(base / "state" / "cache" / cache_name(key), dict(key=key, value=value))
    return config


def cli(config, command, *args):
    result = subprocess.run(
        [sys.executable, "-B", "-m", "reelnester", command, "--config", config, *args],
        capture_output=True,
        check=True,
        timeout=180,
        env=dict(
            PATH=os.environ["PATH"], HOME=str(config.parent), TMPDIR=str(config.parent), PYTHONUTF8="1"
        ),
    )
    return json.loads(result.stdout)


def header(source):
    data = json.loads(
        subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-of",
                "json",
                "-show_entries",
                "format=bit_rate:stream=codec_type,codec_name,width,height,color_transfer,pix_fmt",
                source,
            ],
            check=True,
            capture_output=True,
            timeout=20,
        ).stdout
    )
    video = next(s for s in data["streams"] if s["codec_type"] == "video")
    tracks = [s["codec_name"] for s in data["streams"] if s["codec_type"] == "audio"]
    with source.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return dict(
        width=video["width"],
        height=video["height"],
        transfer=video["color_transfer"],
        pixel_format=video["pix_fmt"],
        tracks=tracks,
        total=int(data["format"]["bit_rate"]),
        sha256=digest,
    )


def expected_primary(case, headers):
    """Independent subset of best-v1 for these H.264, lossless mono, subtitle-free pairs."""
    if case.edit == "cut":
        return None

    def key(side):
        item = headers[side]
        return (
            item["width"] * item["height"],
            item["transfer"] != "bt709",
            len(item["tracks"]),
            item["total"],
        )

    return max("AB", key=key)


def archive_checks(case, plan, repeat, headers):
    winner = expected_primary(case, headers)
    primary = case.path(winner) if winner else None
    group = plan.get("selections", {}).get(primary, {})
    rows = []
    for side in "AB":
        path = case.path(side)
        item = plan["entries"].get(path, {})
        duplicate = bool(primary and primary != path)
        edition = "Director Cut" if ".Directors.Cut" in path else ""
        label = f"{case.name} (2023)"
        target = f"Movies/{label}/{label}" + (" [Director Cut]" if edition else "")
        if duplicate:
            tag = hashlib.sha256(json.dumps(path).encode()).hexdigest()[:10]
            target = f"_Review/Duplicates/{target} [copy-{tag}]"
        media = dict(
            kind="movie",
            id=case.seed,
            name=case.name,
            year="2023",
            season=None,
            episode=None,
            version=edition,
        )
        correct = (
            item.get("status") == ("duplicate" if duplicate else "move")
            and item.get("target") == target + ".mkv"
            and item.get("winner") == (primary if duplicate else None)
            and media.items() <= (item.get("media") or {}).items()
            and not item["media"].get("edition")
        )
        proof = item.get("evidence", [])
        reason = group.get("reason")
        h = headers[side]
        stream = f"{h['width']}×{h['height']} h264"
        if primary:
            traced = (
                reason in proof
                and reason in item.get("reason", "")
                and set(group["members"]) == {case.path(s) for s in "AB"}
                and group["primary_target"] == plan["entries"][primary]["target"]
                and any(stream in line and h["tracks"][0] in line for line in proof)
            )
        else:
            traced = item.get("reason") == "作品与元数据一致" and (
                not edition or "片源版本标记 Director Cut" in proof
            )
        rows.append(
            dict(
                id=f"{case.name}-{side}",
                status=item.get("status"),
                automatic=item.get("status") in ("move", "duplicate", "keep"),
                supported=True,
                error=not item,
                correct=correct,
                replayed=correct and repeat["entries"].get(path) == item,
                explained=bool(correct and traced and f"TMDB movie/{case.seed} · {label}" in proof),
            )
        )
    return rows


def vote(expected, winner):
    return "U" if not winner else "W" if winner == expected else "L"


def assess(case, primary, pairs):
    """A missing or malformed answer never earns a win or an explicit abstention."""
    sides = {case.path(s): s for s in "AB"}
    pair = pairs[0] if len(pairs) == 1 else {}
    decision = pair.get("decision")
    winner = sides.get(pair.get("winner"))
    valid = (
        {"primary", "winner", "reason"} <= pair.keys()
        and {pair.get("left"), pair.get("right")} == sides.keys()
        and pair.get("primary") == (case.path(primary) if primary else None)
        and isinstance(pair.get("reason"), str)
        and bool(pair["reason"].strip())
        and (
            decision == "suggest"
            and winner is not None
            or decision == "fallback"
            and pair["winner"] is None
        )
    )
    reason = pair.get("reason", "") if valid else ("缺失" if not pairs else "输出不符合约定")
    if not re.fullmatch(r"[\w ，。；、（）()·×%±.<>≤≥-]{1,240}", reason):
        reason = "说明包含未公开字段"
    if case.expected:
        outcome = vote(case.expected, winner if valid else None)
    elif any(p.get("decision") == "suggest" or p.get("winner") is not None for p in pairs):
        outcome = "false_suggestion"
    else:
        outcome = "abstained" if valid else "missing"
    return dict(advice=winner if valid else None, outcome=outcome, reason=reason, valid=valid)


def ratio(k, n):
    return k / n if n else None


def fractions(outcomes):
    w, loss, u = (outcomes.count(key) for key in "WLU")
    n = w + loss + u
    return dict(
        N=n,
        W=w,
        L=loss,
        U=u,
        win=ratio(w, n),
        decided_win=ratio(w, w + loss),
        coverage=ratio(w + loss, n),
        ci95=interval(w, n),
    )


def metrics(rows):
    selected = [r for r in rows if r["expected"]]
    controls = [r["outcome"] for r in rows if not r["expected"]]
    objects = [obj for r in rows for obj in r["objects"]]
    automatic = [obj for obj in objects if obj["automatic"]]
    current = fractions([r["outcome"] for r in selected])
    baseline = fractions([vote(r["expected"], r["primary"]) for r in selected])
    return dict(
        picture=current,
        baseline=baseline,
        delta_win=current["win"] - baseline["win"] if selected else None,
        R=len(controls),
        abstained=controls.count("abstained"),
        false_suggestions=controls.count("false_suggestion"),
        missing_controls=controls.count("missing"),
        picture_replays=sum(r["replay"] for r in rows),
        total=len(rows),
        M1=rate(automatic, "correct", ci=True),
        M8=rate(objects, "replayed"),
        M9=rate(automatic, "explained"),
        review=sum(obj["status"] == "review" for obj in objects),
        errors=sum(bool(r["error"]) for r in rows),
    )


def preview(case, base, row):
    generate(case, base)
    config = configure(case, base)
    headers = row["headers"] = {s: header(base / "library" / case.path(s)) for s in "AB"}
    result = cli(config, "all")
    state = base / "state"
    plan = read(state / "plan.json")
    primary = next(iter(plan.get("selections", {})), None)
    row["primary"] = next((s for s in "AB" if case.path(s) == primary), None)
    row["objects"] = archive_checks(case, plan, read(state / "repeat/plan.json"), headers)
    pair = next(iter(plan["content"]["pairs"]), {})
    row["content"] = pair.get("verdict")
    row["conflict"] = pair.get("cut_conflict")
    row["aligned_windows"] = len(pair.get("av", {}).get("windows", []))
    row["ready"] = bool(row["primary"] and row["content"] == "transcode" and not row["conflict"])
    if result["unavailable"] or not result["verification"]["replayed"] or plan["content"]["limited"]:
        raise ValueError("incomplete preview")
    return config, plan


def trial(case):
    row = dict(
        asdict(case),
        expected=case.expected,
        primary=None,
        content=None,
        ready=False,
        replay=False,
        error=None,
    )
    row.update(assess(case, None, []))
    row["objects"] = [
        dict(id=f"{case.name}-{s}", automatic=False, error=True, status=None) for s in "AB"
    ]
    with TemporaryDirectory() as temp:
        base = Path(temp)
        stage = "preview"
        try:
            config, plan = preview(case, base, row)
            stage = "picture"
            result = cli(config, "picture")
            state = base / "state"
            report = (state / result["report"]).resolve()
            page = (state / result["page"]).resolve()
            if not result["ok"] or not all(
                p.is_relative_to(state.resolve()) and p.is_file() and p.stat().st_size
                for p in (report, page)
            ):
                raise ValueError("missing result")
            pairs = read(report)["pairs"]
            row.update(assess(case, row["primary"], pairs))
            if pairs and not row["valid"]:
                row["error"] = "invalid_pair"
            if row["advice"] and not row["ready"]:
                row["error"] = "unsafe_suggestion"
                if case.expected:
                    row["outcome"] = "U"
            stage = "replay"
            shutil.rmtree(base / "library")
            replay = cli(config, "picture", "--replay", result["id"])
            row["replay"] = (
                replay.get("ok") is True
                and replay.get("id") == result["id"]
                and read(report)["pairs"] == pairs
                and read(state / "plan.json") == plan
            )
            if not row["replay"]:
                raise ValueError("mismatched replay")
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            subprocess.SubprocessError,
        ) as exc:
            row["error"] = f"{stage}/{type(exc).__name__}"
    return row


def pct(value):
    return "未测" if value is None else f"{100 * value:.2f}%"


def markdown(report):
    m = report["overall"]
    lines = [
        "# 独立画面盲测",
        "",
        f"{VERSION} · Python {platform.python_version()} · {report['ffmpeg']} · {report['platform']}",
        f"候选源码 SHA-256 为 `{report['source_sha256']}`，评分脚本 SHA-256 为 `{report['script_sha256']}`。",
        "",
        "每部合成短片独立建库，两版各自匿名，作品与开发集分离。每组一票。"
        "画面优胜依据为未退化的 320×180 无损母版。清晰度标签来自预设处理，未使用候选读数或主观投票。",
        "W、L、U 分别计正确、误选、未决。主胜率为 W/N，决出胜率为 W/(W+L)，覆盖率为 (W+L)/N。"
        "漏检与可比组主动回退均计入 U。R 单列应回退组，正确回退不计胜。基线取同批 best-v1 实际主版。",
        "",
        "|分层|N|W/L/U|主胜率|决出胜率|覆盖率|基线 W/L/U|基线胜率|R|回退/误判/缺失|",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    groups = {"全部": m, **report["layers"]}
    for label, sample in groups.items():
        p, b = sample["picture"], sample["baseline"]
        lines.append(
            f"|{label}|{p['N']}|{p['W']}/{p['L']}/{p['U']}|{pct(p['win'])}|{pct(p['decided_win'])}|"
            f"{pct(p['coverage'])}|{b['W']}/{b['L']}/{b['U']}|{pct(b['win'])}|{sample['R']}|"
            f"{sample['abstained']}/{sample['false_suggestions']}/{sample['missing_controls']}|"
        )
    lines.extend(
        [
            "",
            f"相对基线的主胜率变化为 {m['delta_win'] * 100:+.2f} 个百分点。"
            f"移除临时媒体库后画面报告重放一致 {m['picture_replays']}/{m['total']} 组。运行或协议异常 {m['errors']} 组。",
            "",
            "## 归档预览",
            "",
            "每个文件版本计一个对象。M1 独立核对电影标识、年份、无季集、剪辑、主副关系及完整目标名。"
            "M8 要求预标归属正确且 all 的离线重放逐项一致。M9 核对作品证据、主副选择依据及去向。"
            "画面建议与自动归档分开计分。Wilson 双侧 95% 区间仅描述本组合成样本，不能证明产品目标。",
            "",
            "|分层|M1|M1 区间|M8|M9|复核|",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for label, sample in groups.items():
        parts = [
            f"{sample[k]['numerator']}/{sample[k]['denominator']}"
            if sample[k]["denominator"]
            else "未测"
            for k in ("M1", "M8", "M9")
        ]
        bounds = "–".join(map(pct, sample["M1"]["ci95"] or [])) or "未测"
        lines.append(f"|{label}|{parts[0]}|{bounds}|{parts[1]}|{parts[2]}|{sample['review']}|")
    lines.extend(
        [
            "",
            "## 逐组记录",
            "",
            "|作品|分层|真值依据|预标|内容|主版|建议|计分|原因|异常|",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
    )
    for row in report["cases"]:
        lines.append(
            f"|{row['name']}|{row['layer']}|{row['truth']}|{row['expected'] or 'R'}|"
            f"{row['content'] or '缺失'}|{row['primary'] or '—'}|{row['advice'] or '—'}|"
            f"{row['outcome']}|{row['reason']}|{row['error'] or '—'}|"
        )
    lines.extend(
        [
            "",
            "## 复跑与边界",
            "",
            "使用项目固定的 Python、FFmpeg（含 libx264 的 8/10 bit 编码）和 ffprobe，在项目根目录运行"
            " `python -B -m tests.picture_blind --out build/picture-blind`。"
            "公开后的同一套样本仅用于回归。JSON 包含固定种子、样本摘要、分层及失败编号。",
            "仅覆盖离线合成电影预览与建议。音轨用不同能量包络的有声噪声代替对白，异配音场景完全替换首轨。"
            "HDR 通过 10 bit 码值及传递函数标签模拟，未验证真实母带、显示效果或设备播放。"
            "未运行真实媒体、服务器、写入移动或回滚，未覆盖其他平台及全部产品指标。",
        ]
    )
    return "\n".join(lines) + "\n"


def benchmark():
    root = Path(__file__).resolve().parents[1]
    source = hashlib.sha256()
    for path in sorted((root / "reelnester").glob("*.py")):
        source.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    rows = [trial(case) for case in cases()]
    return dict(
        sample=VERSION,
        seed=SEED,
        source_sha256=source.hexdigest(),
        script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        release=tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"][
            "version"
        ],
        platform=f"{platform.system()} {platform.machine()}",
        python=platform.python_version(),
        ffmpeg=" ".join(subprocess.check_output(["ffmpeg", "-version"], text=True).split()[:3]),
        overall=metrics(rows),
        layers={name: metrics([r for r in rows if r["layer"] == name]) for name in LAYERS},
        cases=rows,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    out = parser.parse_args().out
    result = benchmark()
    write(out / "report.json", result)
    write_text(out / "report.md", markdown(result))
    print(json.dumps(result["overall"], ensure_ascii=False, indent=2))
    return int(bool(result["overall"]["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
