"""A self-contained review of the proposed metadata, with no network references."""

from base64 import b64encode
from html import escape

_KINDS = {"movie": "电影", "tvshow": "整剧", "season": "季", "collection": "合集"}
_FIELDS = {
    "id": "TMDB",
    "season": "季号",
    "members": "成员",
    "title": "标题",
    "originaltitle": "原名",
    "year": "年份",
    "plot": "简介",
    "lockdata": "整份锁定",
}
_ACTIONS = {
    "keep": "保留原件",
    "same": "相同",
    "locked": "已锁定",
    "unavailable": "来源无图",
    "add": "补缺",
    "review": "仅候选",
    "hold": "暂停",
}


def _credit(credit):
    if not credit:
        return "—"
    text = f"{credit['source']} · {credit['requested']}"
    if credit["language"] == "unknown":
        text += "（实际语言未知）"
    return escape(text + (" · 回退" if credit["fallback"] else ""))


def _fields(entry):
    rows = []
    nfo = entry["nfo"]
    for k, change in nfo.get("changes", {}).items():
        credit = entry["credits"].get(k)
        candidate = nfo["candidate"].get(k, "")
        if k in {"id", "season", "members"}:
            credit = entry["identity_source"]
            candidate = ",".join(map(str, entry[k])) if k == "members" else str(entry[k])
        if not candidate and not change["before"] and change["action"] != "locked":
            continue
        rows.append(
            f'<div class="row"><b>{_FIELDS[k]}</b>'
            f"<span><small>原值</small>{escape(change['before']) or '—'}</span>"
            f"<span><small>来源值</small>{escape(candidate) or '—'}<em>{_credit(credit)}</em></span>"
            f"<strong>{_ACTIONS[change['action']]}</strong></div>"
        )
    return "".join(rows)


def _file(label, item):
    paths = [*item["existing"], *item.get("nfo", {}), *([item["target"]] if "target" in item else [])]
    return f"<p>{label} · <strong>{_ACTIONS[item['action']]}</strong>　{escape(' · '.join(paths))}</p>"


def _section(entry, images):
    poster = entry["poster"]
    art = ""
    if "sha256" in poster:
        blob = b64encode(images[poster["sha256"]]).decode("ascii")
        art = (
            f'<img loading="lazy" alt="来源海报" src="data:image/jpeg;base64,{blob}">'
            f"<em>{_credit(poster['credit'])}</em>"
        )
    nfo = entry["nfo"]
    warning = ""
    if "conflict" in entry:
        warning = f'<p class="hold">此项不交付　{escape(entry["conflict"])}</p>'
    return (
        f"<section><div><strong>{_KINDS[entry['kind']]} · {entry['id']}</strong>"
        f"<h2>{escape(entry['directory'])}</h2>{warning}{_file('NFO', nfo)}{_fields(entry)}</div>"
        f"<aside>{_file('海报', poster)}{art}</aside></section>"
    )


_STYLE = """
*{box-sizing:border-box}body{font:15px/1.6 system-ui,sans-serif;background:#f4f7f6;color:#1c3333;
margin:0 auto;max-width:1180px;padding:28px;overflow-wrap:anywhere}
h1,h2,p{margin:0 0 10px}h1{font-size:28px}h2{font-size:20px}
section{display:grid;grid-template-columns:1fr 205px;gap:26px;background:white;
border:1px solid #dce5e2;border-radius:14px;padding:24px;margin:22px 0}
.row{display:grid;grid-template-columns:76px 1fr 1.35fr 70px;gap:12px;padding:10px 0;
border-top:1px solid #dce5e2}span{white-space:pre-wrap}
em,small,code{display:block;font-size:13px;color:#556969;font-style:normal}
strong{color:#116553}.hold{color:#91540a}img{max-width:170px;max-height:260px;width:100%;object-fit:contain}
@media(max-width:780px){body{padding:14px}section{padding:14px;grid-template-columns:100%;gap:12px}
.row{grid-template-columns:1fr 1fr}.row strong{grid-row:1;grid-column:2}}
"""


def html(manifest, images):
    return (
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:">"""
        f"<title>元数据预览 · ReelNester</title><style>{_STYLE}</style><main>"
        "<h1>元数据与海报预览</h1>"
        f"<p>语言顺序　{escape(' → '.join(manifest['languages']))}</p>"
        "<p>确认后仅导出到本地状态目录。deploy 只含缺件，candidates 仅供人工比对。原库保持不变。</p>"
        f"<code>确认指纹　{manifest['fingerprint']}</code>"
        + "".join(_section(entry, images) for entry in manifest["items"])
        + "</main></html>"
    )
