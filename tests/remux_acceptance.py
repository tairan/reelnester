"""Exercise remux on a synthetic, offline pair of Matroska editions."""

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import demo
from reelnester.io import read, write, write_text
from reelnester.providers import cache_name
from reelnester.tree import digest, require
from tests.arrivals_acceptance import snapshot
from tests.batch_acceptance import _cli
from tests.benchmark import ROOT, display, rate
from tests.content_samples import _second
from tests.picture_example import LEFT, RIGHT, _encode


def prepare(base: Path, *, variant="ok") -> dict:
    """Create the two inputs and offline cache only. Run all before remux."""
    require(variant in {"ok", "chapters", "default", "late", "fps"}, "unknown remux sample")
    base = base.resolve()
    require(not base.exists() or not any(base.iterdir()), "use a new or empty output directory")
    root, state = base / "library", base / "state"
    state.mkdir(parents=True)
    with TemporaryDirectory(dir=base) as tmp:
        folder = Path(tmp)
        (demo.prepare(folder / "sample").state / "cache").rename(state / "cache")
        movie = state / "cache" / cache_name(("detail", "movie", 902))
        detail = read(movie)
        detail["value"]["runtime"] = 1
        write(movie, detail)
        video, audio = folder / "grid.gray", folder / "noise.u8"
        units = [_second(5180 + i) for i in range(24)]
        video.write_bytes(b"".join(v for v, _ in units))
        audio.write_bytes(b"".join(a for _, a in units))
        chapters, captions = folder / "chapters.txt", folder / "captions.srt"
        write_text(
            chapters,
            ";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1\nSTART=0\nEND=12\ntitle=Dawn\n"
            "[CHAPTER]\nTIMEBASE=1/1\nSTART=12\nEND=24\ntitle=Dusk\n",
        )
        write_text(
            captions,
            "1\n00:00:01,500 --> 00:00:03,000\n[风声]\n\n2\n00:00:18,750 --> 00:00:20,250\n[钟声]\n",
        )
        common = (
            "-c:v libx264 -preset veryfast -bf 2 -g 24 -x264-params b-adapt=0 "
            "-default_mode passthrough -disposition:0 default -disposition:1 default "
            "-metadata:s:0 title=Observatory -metadata:s:1 language=eng -metadata:s:1 title=Original"
        ).split()
        _encode(
            root / LEFT,
            *"-f rawvideo -pix_fmt gray -s 16x12 -r 12 -i".split(),
            video,
            *"-f u8 -ar 1000 -ac 1 -i".split(),
            audio,
            "-i",
            chapters,
            *"-map 0:v -map 1:a -map_chapters 2 -c:a flac -ar 8000".split(),
            "-vf",
            "scale=320:240:flags=bilinear,format=yuv420p",
            *common,
        )
        dub = folder / "dub.u8"
        dub.write_bytes(b"".join(_second(7200 + i)[1] for i in range(24)))
        _encode(
            root / RIGHT,
            "-i",
            root / LEFT,
            "-i",
            captions,
            *"-f u8 -ar 1000 -ac 1 -i".split(),
            dub,
            *"-map 0:v -map 0:a -map 2:a -map 1:s -c:a:0 copy -c:a:1 flac -ar:a:1 8000 -c:s srt".split(),
            "-map_chapters",
            "-1" if variant == "chapters" else "0",
            "-vf",
            "scale=160:120" + (",fps=24" if variant == "fps" else ""),
            *(["-filter:a:1", "atrim=start=1"] if variant == "late" else []),
            *common,
            "-disposition:2",
            "default" if variant == "default" else "0",
            *"-metadata:s:2 language=zho -metadata:s:2 title=配音 -disposition:3 forced+hearing_impaired "
            "-metadata:s:3 language=zho -metadata:s:3 title=字幕".split(),
        )
    config = base / "library.toml"
    write_text(config, 'state="state"\nroot="library"\nbest_version=true\ncompare_content=true\n')
    return dict(config=config, root=root, state=state, primary=LEFT, donor=RIGHT, tracks=[2, 3])


def _probe(path):
    """Compare packets within each stream. Matroska can change the interleaving."""
    fields = (
        "stream=index,codec_name,time_base,has_b_frames,extradata_hash:stream_tags=language,title:"
        "stream_disposition=default,forced,hearing_impaired:chapter=start_time,end_time:chapter_tags=title:"
        "packet=stream_index,pts,duration,data_hash"
    )
    command = ["ffprobe", "-v", "error", "-show_entries", fields, "-show_data_hash", "sha256"]
    data = json.loads(subprocess.check_output([*command, "-of", "json", path], timeout=20))
    streams = data["streams"]
    for stream in streams:
        stream["packets"] = []
    for packet in data["packets"]:
        streams[packet["stream_index"]]["packets"].append(
            (packet["pts"], packet.get("duration"), packet["data_hash"])
        )
    return streams, data["chapters"]


def _playback(primary, donor, output):
    original, chapters = _probe(primary)
    extra, other_chapters = _probe(donor)
    streams, final_chapters = _probe(output)
    require(
        streams == original + extra[2:]
        and chapters == other_chapters == final_chapters
        and len(chapters) == 2
        and streams[0]["has_b_frames"] > 0
        and all(s["packets"] for s in streams),
        "changed stream, timing, chapter or packet",
    )
    captions = subprocess.check_output(
        [
            *"ffmpeg -nostdin -v error -xerror -threads 1 -i".split(),
            output,
            *"-map 0:v -map 0:a -f null - -map 0:s -f srt -".split(),
        ],
        timeout=30,
    ).decode("utf-8")
    require("[风声]" in captions and "[钟声]" in captions, "subtitle decode failed")
    return [len(s["packets"]) for s in streams]


def _trace(plan, catalog, proposal, proof):
    """Count one automatic pair decision. Track choices and publication are manual."""
    (pair,) = plan["content"]["pairs"]
    windows = pair["av"]["windows"]
    media = proof["media"]
    donor = catalog["streams"]["donor"]
    return (
        proposal["primary"] == LEFT
        and proposal["donor"] == RIGHT
        and proposal["reason"] == "实测画面像素优先"
        and proof["policy"] == "remux-v1"
        and proposal["output"] == f"remux/{digest(proof)}/output.mkv"
        and proof["plan_id"] == plan["plan_id"]
        and pair["verdict"] == "transcode"
        and len(windows) == 5
        and all(abs(w["offset"]) <= 0.001 for w in windows)
        and windows == proposal["windows"] == catalog["windows"]
        and proposal["tracks"] == media["tracks"] == [2, 3]
        and all(proof[key] == proposal[key] for key in ("primary", "donor", "reason", "windows"))
        and all(
            catalog["streams"][name] == media[name]["streams"]
            and len(media[name]["measurements"]) == count
            and len(media[name]["chapters"]) == 2
            for name, count in (("primary", 2), ("donor", 4))
        )
        and [s["codec"] for s in donor] == ["h264", "flac", "flac", "subrip"]
        and [s["language"] for s in donor[1:]] == ["eng", "zho", "zho"]
        and [s["title"] for s in donor] == ["Observatory", "Original", "配音", "字幕"]
        and donor[1]["default"]
        and not donor[2]["default"]
        and donor[3]["forced"]
        and "hearing_impaired" in donor[3]["disposition"]
    )


def evaluate(base: Path):
    sample = prepare(base)
    cfg, root, state = sample["config"], sample["root"], sample["state"]
    before = snapshot(root)
    preview = _cli(cfg, "all")
    plan = read(state / "plan.json")
    require(not preview["unavailable"] and plan["entries"][RIGHT]["winner"] == LEFT, "wrong edition")
    _cli(cfg, "preflight")
    frozen = {
        state / f: (state / f).read_bytes() for f in ("preflight.json", "plan.json", "evidence.json")
    }
    lost = set()

    def checkpoint():
        current = snapshot(root)
        for path in (LEFT, RIGHT):
            node = current.get(path)
            if not node or node.identity != before[path].identity or node.digest != before[path].digest:
                lost.add(path)
        require(all(path.read_bytes() == data for path, data in frozen.items()), "preview changed")
        return current == before

    args = (cfg, "remux", "--donor", RIGHT)
    catalog = _cli(*args)
    proposal = _cli(*args, "--track", "2", "--track", "3")
    fingerprint = proposal["fingerprint"]
    require(
        catalog["phase"] == "catalog"
        and proposal["phase"] == "proposed"
        and re.fullmatch("[0-9a-f]{64}", fingerprint)
        and proposal["output"] == f"remux/{fingerprint}/output.mkv"
        and proposal["proposal"] == f"remux/{fingerprint}/proposal.json"
        and proposal["receipt"] == f"remux/{fingerprint}/receipt.json"
        and proposal["free_bytes"] >= proposal["required_bytes"] > 0
        and checkpoint(),
        "unsafe proposal",
    )
    output = state / proposal["output"]
    proof = read(state / proposal["proposal"])
    explained = _trace(plan, catalog, proposal, proof)
    confirm = (cfg, "remux", "--confirm", fingerprint)
    # Only remove our own unchanged collision marker after a specific refusal.
    with output.open("xb") as handle:
        handle.write(b"occupied")
    occupied = snapshot(output.parent)[output.name]
    _cli(*confirm, reject="remux output already occupied")
    changed = snapshot(output.parent).get(output.name) != occupied
    require(not changed and checkpoint(), "overwrote occupied output or changed source")
    output.unlink()

    published = _cli(*confirm)
    original = snapshot(output.parent)[output.name]
    receipt = read(state / proposal["receipt"])["record"]
    intact = checkpoint()
    packets = _playback(root / LEFT, root / RIGHT, output)
    again = _cli(*confirm)
    require(
        published["phase"] == again["phase"] == receipt["phase"] == "published"
        and published["sha256"] == again["sha256"] == receipt["sha256"] == original.digest
        and receipt["media"]["decoded"]
        and [m["packet_count"] for m in receipt["media"]["measurements"]] == packets
        and snapshot(output.parent)[output.name] == original
        and published["output"] == proposal["output"],
        "output changed on retry",
    )
    intact = checkpoint() and intact
    rollback = _cli(cfg, "remux", "--rollback", fingerprint)
    saved = read(state / proposal["receipt"])["record"]
    restored = (
        checkpoint()
        and rollback["phase"] == saved["phase"] == "rolled_back"
        and set(snapshot(output.parent)) == {"proposal.json", "receipt.json"}
    )
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    return dict(
        sample="remux-1",
        version=project["version"],
        platform=platform.system(),
        python=platform.python_version(),
        ffmpeg=subprocess.check_output(["ffmpeg", "-version"], text=True).split()[2],
        packets=packets,
        offsets=[w["offset"] for w in proposal["windows"]],
        decoded=True,
        M3=dict(numerator=len(lost), denominator=2, failures=sorted(lost), value=len(lost)),
        M4=dict(numerator=int(changed), denominator=1, failures=[], value=int(changed)),
        M7=rate([dict(id="rollback", error=False, restored=restored)], "restored"),
        M9=rate([dict(id="selection", error=False, explained=explained)], "explained"),
        ok=bool(intact and not lost and not changed and restored and explained),
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out", type=Path, default=Path("build/remux-check"), help="new or empty folder"
    )
    args = parser.parse_args(argv)
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        parser.error("FFmpeg with libx264 and ffprobe required")
    if args.out.exists() and (not args.out.is_dir() or any(args.out.iterdir())):
        parser.error("use a new or empty output directory")
    with TemporaryDirectory() as home, patch.dict(os.environ, HOME=home):
        result = evaluate(args.out)
    write(args.out / "results.json", result)
    summary = [
        f"# 合并验收 · ReelNester {result['version']}",
        "",
        f"remux-1 · {result['platform']} · Python {result['python']} · FFmpeg {result['ffmpeg']}",
        f"两份合成 MKV，五窗偏移（秒）{result['offsets']}。四轨逐包核验 {result['packets']}，已解码。",
        "",
    ]
    for key, label in (
        ("M3", "原件丢失"),
        ("M4", "未授权覆盖"),
        ("M7", "撤回"),
        ("M9", "资格判定可追溯"),
    ):
        summary.append(f"- {key} {label} {display(key, result[key])}")
    summary += [
        "",
        "仅统计一对版本的自动判定。选轨与确认由人工决定。本脚本未测 M6 中断恢复。",
    ]
    write_text(args.out / "results.md", "\n".join(summary) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not result["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
