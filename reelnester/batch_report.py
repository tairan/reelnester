"""Self-contained version comparison. Only an explicit download leaves the page."""

import json
from base64 import b64encode
from importlib.resources import files

from .report import _policy


def render(plan_id: str, groups: list, actions: dict[str, str]) -> str:
    """Keep arbitrary media metadata in an inert JSON block outside the fixed scripts."""
    data = json.dumps(
        dict(plan_id=plan_id, groups=groups, actions=actions),
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    ).replace("<", r"\u003c")
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; base-uri 'none'; form-action 'none'; style-src {_policy(_CSS)}; script-src {_policy(_JS)}">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>批量复核 · ReelNester</title>
<style>{_CSS}</style>
</head>
<body>
<header><div class="wrap line">
  <div class="brand"><svg viewBox="0 0 36 36" width="30" height="30" aria-hidden="true">
    <rect width="36" height="36" rx="9" fill="#116553"/>
    <path fill="white" d="M7 8h22v20H7z"/>
    <path fill="#116553" d="M9 10h3v3H9zm0 6h3v4H9zm0 7h3v3H9zm15-13h3v3h-3zm0 6h3v4h-3zm0 7h3v3h-3zM15 13l7 5-7 5z"/>
  </svg>ReelNester</div>
  <span class="mode">离线预览 · 不移动文件</span>
</div></header>
<main class="wrap">
  <div class="line title"><h1>批量复核</h1><span id="totals"></span></div>
  <p>勾选整组后，确认按原计划处理，或暂缓整组移动。未决定的组沿用原计划。</p>
  <details class="guide">
    <summary>导出与导入说明 · 计划标识</summary>
    <p>确认原计划会保留主版选择与复核标记，仍可能移入复核区。暂缓时，整组文件和附件都留在原位。</p>
    <p>本页仅在内存中编辑，刷新会丢失更改。导出包含全部决定，导入时会替换上次决定。清空后导出可撤回所有决定。</p>
    <p>将配置和下载文件的路径代入以下命令。导入只重新生成预览，执行前仍需核对。</p>
    <code>reelnester batch-review --config library.toml --decisions local.json</code>
    <p>计划 ID　<code id="plan"></code></p>
  </details>
  <noscript>请启用浏览器脚本后重新打开离线报告。</noscript>
  <section class="panel" aria-label="版本对比">
    <div class="filters">
      <label class="search"><svg width="18" height="18" viewBox="0 0 20 20" aria-hidden="true">
        <circle cx="8" cy="8" r="6"/><path d="M12 12l6 6"/></svg>
        <input id="query" type="search" aria-label="搜索作品、路径或证据" placeholder="搜索作品、路径或证据" autocomplete="off">
      </label>
      <select id="kind" aria-label="分组类型"><option value="">全部类型</option>
        <option value="selection">主版与候选</option><option value="conflict">冲突组</option>
        <option value="review">待复核</option><option value="disc">原盘</option>
        <option value="single">常规组</option>
      </select>
      <select id="decision" aria-label="复核决定"><option value="">全部决定</option>
        <option value="pending">未决定</option><option value="confirm">已确认</option>
        <option value="hold">已暂缓</option>
      </select>
      <button type="button" id="reset">重置筛选</button>
    </div>
    <div class="layout">
      <nav aria-label="按作品分组">
        <div class="line list-head">
          <label><input type="checkbox" id="all" disabled>全选筛选结果</label>
          <span id="count" role="status"></span>
        </div>
        <div id="groups"></div>
      </nav>
      <section id="comparison" aria-label="当前组明细" tabindex="-1">
        <p id="empty" hidden></p>
        <div id="detail" hidden>
          <div class="line heading">
            <h2 id="work"></h2>
            <label><input type="checkbox" id="current">勾选本组</label>
          </div>
          <div class="line meta"><span id="caption"></span><button type="button" id="back">返回列表</button></div>
          <div id="members"></div>
        </div>
      </section>
    </div>
  </section>
  <footer lang="en">This product uses the TMDB API but is not endorsed or certified by TMDB.</footer>
</main>
<section class="bar" aria-label="批量操作">
  <div class="wrap">
    <div class="selection">
      <span id="selected" role="status"></span><button type="button" id="uncheck" disabled>取消勾选</button>
    </div>
    <div class="actions">
      <button type="button" id="confirm" disabled>确认原计划</button>
      <button type="button" id="hold" disabled>暂缓移动</button>
      <button type="button" id="undo" title="撤销上一次批量更改" disabled>撤销</button>
    </div>
    <div class="actions save">
      <button type="button" id="restore" title="恢复打开报告时的全部决定" disabled>还原更改</button>
      <button type="button" id="clear" title="清空所有组的决定，包括隐藏组" disabled>清空决定</button>
      <button type="button" id="export" title="下载全部决定为 JSON" aria-describedby="feedback" disabled>导出决定</button>
    </div>
    <p id="feedback" role="status"></p>
  </div>
</section>
<script type="application/json" id="data">{data}</script>
<script>{_JS}</script>
</body></html>"""


_CSS = """
:root{font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
 color:#1c3333;background:#f4f7f6;--green:#116553;--line:#dce5e2;--muted:#536969;--gold:#91540a;
 --tint:#e8f5ef;font-variant-numeric:tabular-nums;scroll-padding-bottom:120px}
*{box-sizing:border-box}
body,p,h1,h2,h3,ul{margin:0}
body{min-height:100vh;display:flex;flex-direction:column}
[hidden]{display:none!important}
button,input,select{font:inherit;color:inherit;min-width:0;background:white;accent-color:var(--green)}
button,select,summary,input[type=checkbox],label{cursor:pointer}
button,select,input[type=search]{border:1px solid #c9d9d5;border-radius:7px;padding:7px 12px;min-height:40px}
button{font-weight:550}
button:enabled:hover,summary:hover{color:var(--green);background:#f1f7f4}
button:disabled{cursor:default;opacity:.48}
:focus-visible{outline:3px solid #247cce;outline-offset:2px}
input[type=checkbox]{width:17px;height:17px;margin:0;flex-shrink:0}
.wrap{width:min(1200px,94%);margin-inline:auto}
header,.bar{background:white}
header{border-bottom:1px solid var(--line)}
.line,.brand,label,.actions,.selection{display:flex;align-items:center;gap:9px}
.line{justify-content:space-between}
header .line{min-height:60px}
.brand{font-weight:750;font-size:20px;letter-spacing:-.6px}
.mode,.state,.tag{display:inline-block;border-radius:5px;padding:2px 7px;font-size:12px;font-weight:600}
.mode,.confirm,.primary{background:var(--tint);color:var(--green)}
.hold,.conflict,.review{color:var(--gold);background:#fff2da}
main{flex:1}
.title{margin:20px 0 4px;flex-wrap:wrap}
h1{font-size:26px;letter-spacing:-.5px}
main>p,.guide,#totals,#count,.meta,.pending,#feedback,footer{color:var(--muted)}
.guide{font-size:13px;margin:4px 0 16px;overflow-wrap:anywhere}
.guide p{margin-top:5px}
summary{color:var(--green);width:fit-content;font-weight:550}
code{user-select:all}
.panel{border:1px solid var(--line);border-radius:12px;background:white}
.filters{display:grid;grid-template-columns:minmax(0,1fr) 165px 150px auto;gap:10px;
 padding:15px 18px;border-bottom:1px solid var(--line)}
.search{position:relative}
.search svg{position:absolute;left:12px;fill:none;stroke:var(--muted);stroke-width:1.8}
#query{width:100%;padding-left:38px}
#reset,#back,#uncheck,#restore,#clear{color:var(--green);border:0;padding:4px 7px}
.layout{display:grid;grid-template-columns:clamp(270px,27%,325px) minmax(0,1fr)}
nav{border-right:1px solid var(--line)}
.list-head{min-height:54px;padding:0 16px;font-size:13px;border-bottom:1px solid var(--line)}
#groups{max-height:62vh;overflow:auto;border-bottom-left-radius:12px}
.work,.group{display:flex;align-items:center;gap:8px;padding:0 14px 0 10px;overflow-wrap:anywhere}
.work{background:#f5f8f7;border-block:1px solid var(--line);padding-block:5px;min-height:38px;font-size:13px}
.work:first-child{border-top:0}
.group button{flex:1;text-align:left;padding:10px 0;background:transparent;border:0;
 overflow-wrap:anywhere;font-weight:500;line-height:1.5}
.group label,.work label{padding:8px 6px}
.group:hover{background:#f1f7f4}
.group.active{background:var(--tint);box-shadow:inset 3px 0 var(--green)}
.group.active button{color:var(--green);font-weight:650}
.group button:focus-visible{outline-offset:-2px}
.group+.group{border-top:1px solid #edf2f0}
.group small{display:block;margin-top:2px;font-size:12px;font-weight:450;color:var(--muted)}
.group .state{flex:none}
.work strong{padding-left:6px}
.work label+strong{padding-left:0}
#comparison{padding:13px 20px 18px;overflow-wrap:anywhere;min-width:0}
#empty{padding:50px 0;text-align:center;color:var(--muted)}
.heading label,#back{flex:none;color:var(--green);font-size:13px}
.heading label{min-height:38px}
h2{font-size:19px;line-height:1.4}
.meta{font-size:13px;margin-bottom:10px;flex-wrap:wrap}
#back{display:none}
h3{font-size:14px;margin-top:17px}
table{border-collapse:collapse;width:100%;table-layout:fixed}
td,th{text-align:left;vertical-align:top;border-bottom:1px solid var(--line);padding:9px 12px}
td+td,th+th{border-left:1px solid var(--line)}
th{font-weight:550;background:#f5f8f7}
th:first-child{width:90px;color:var(--muted);font-size:13px}
thead{position:sticky;top:0;z-index:1}
thead th{vertical-align:middle}
td{white-space:pre-wrap;unicode-bidi:isolate}
td bdi{font-weight:580}
.tag{background:#edf2f6;color:#435e70}
.tag.primary{color:var(--green);background:#def1e8}
.variant{max-width:100%;min-height:36px;padding:3px 6px}
.targets bdi{color:var(--green)}
.assets{margin-top:15px}
.assets li{padding:10px 0;border-bottom:1px solid var(--line);list-style:none;white-space:pre-wrap}
.assets ul{padding:0}
.assets p{color:var(--muted);font-size:13px}
footer{padding:18px 0;font-size:12px}
footer::before{display:block;width:96px;height:13px;margin-bottom:6px;content:"";
 background:center/contain no-repeat url(data:image/svg+xml;base64,TMDB_LOGO)}
.bar{position:sticky;bottom:0;z-index:2;border-top:1px solid #cddbd7;box-shadow:0 -4px 14px #173a3406}
.bar .wrap{display:grid;align-items:center;grid-template-columns:auto 1fr auto;gap:3px 16px;
 padding:10px 0 max(10px,env(safe-area-inset-bottom))}
#selected{font-weight:600}
#feedback{font-size:13px;grid-column:1/-1}
#confirm{border-color:var(--green);color:var(--green)}
#export{background:var(--green);border-color:var(--green);color:white}
#export:enabled:hover{background:#0c5244}
@media(max-width:950px){
 .bar .wrap{grid-template-columns:1fr auto}
 .selection{grid-column:1/-1;justify-content:space-between}
 #uncheck{min-height:30px}
 :root{scroll-padding-bottom:156px}
 #comparison{padding-inline:13px}
 th:first-child{width:72px}
 td,th{padding:9px 7px}
}
@media(max-width:760px){
 .wrap{width:calc(100% - 26px)}
 header .line{min-height:52px}
 .brand{font-size:18px}
 .title{margin-top:13px;gap:4px}
 h1{font-size:22px}
 #totals,.guide{font-size:12px}
 .guide{margin-bottom:12px}
 .filters{grid-template-columns:1fr 1fr auto;gap:7px;padding:10px}
 .search{grid-column:1/-1}
 #query{font-size:16px}
 .filters select,#reset{padding-inline:5px;font-size:13px}
 .layout{display:block}
 nav{border-right:0;border-bottom:1px solid var(--line)}
 #groups{max-height:26vh;border-radius:0}
 .list-head{min-height:43px;padding-inline:15px}
 .work{min-height:31px}
 .group button{padding-block:6px}
 #comparison{padding:10px;scroll-margin-block:6px}
 h2{font-size:17px}
 .meta{margin-bottom:4px}
 #back{display:block;min-height:34px;padding-inline:3px}
 .bar .wrap{gap:3px 5px}
 .actions{gap:5px}
 .actions button{padding-inline:8px}
}
@media(max-width:580px){
 :root{scroll-padding-bottom:200px}
 .bar .wrap{display:block;padding-top:4px}
 .actions button{flex:1;font-size:13px;padding-inline:2px}
 .save{margin:4px 0}
 #feedback{font-size:12px}
 .selection{font-size:13px}
 table,tbody,thead{display:block}
 tr{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}
 .solo tr{grid-template-columns:minmax(0,1fr)}
 th:first-child{width:auto;grid-column:1/-1;padding:5px 6px}
 thead th:first-child{display:none}
 td,thead th{padding:7px 6px;font-size:13px}
 thead th:nth-child(2){border-left:0}
 .variant{font-size:13px;padding-inline:3px}
 .mode{font-size:11px;padding-inline:5px}
}
@media(max-height:480px){.bar{position:static}}
""".replace(
    "TMDB_LOGO", b64encode(files("reelnester").joinpath("tmdb.svg").read_bytes()).decode("ascii")
)


_JS = r"""
'use strict';
const $ = id => document.getElementById(id);
const {plan_id, groups, actions} = JSON.parse($('data').textContent);
const decisions = new Map(Object.entries(actions)), selected = new Set(), undo = [];
const kinds = Object.fromEntries(Array.from($('kind').options, option => [option.value, option.text]));
const states = {confirm:'已确认', hold:'已暂缓', pending:'未决定'};
const roles = {primary:'主版', candidate:'候选', video:'视频', attachment:'附件', disc:'原盘'};
const statusText = {keep:'留在原位', move:'按计划移动', duplicate:'保留副本', review:'待复核', system:'系统项'};
const normalized = text => text.normalize('NFC').toLowerCase();
const currentState = group => decisions.get(group.id) || 'pending';
const small = matchMedia('(max-width:760px)');
let active, visible = [];

function add(parent, tag, text, className) {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (className) el.className = className;
    parent.append(el);
    return el;
}
function path(parent, value) {
    const cut = value.lastIndexOf('/') + 1;
    parent.append(value.slice(0, cut));
    add(parent, 'bdi', value.slice(cut));
}
function duration({seconds}) {
    if (!Number.isFinite(seconds) || seconds < 0) return '未知';
    return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
        .map(n => String(n).padStart(2, '0')).join(':');
}
function rate(n) {
    if (n < 1000) return n + ' bps';
    return n < 1e6 ? (n / 1000).toFixed(1) + ' kbps' : (n / 1e6).toFixed(2) + ' Mbps';
}
function language(code) {
    return code && code !== 'und' ? code : '语言未知';
}
function video(p) {
    const size = p.width && p.height ? p.width + ' × ' + p.height : null;
    return [size, p.codec, p.hdr, p.bit_depth && p.bit_depth + ' bit',
            p.video_bitrate && '视频 ' + rate(p.video_bitrate), p.bitrate && '总计 ' + rate(p.bitrate)]
        .filter(Boolean).join(' · ') || '未知';
}
function audio({audio}) {
    if (!Array.isArray(audio)) return '未知';
    return audio.map(t => [language(t.language), t.codec, t.channels && t.channels + ' 声道',
        t.bitrate && rate(t.bitrate)].filter(Boolean).join(' · ')).join('\n') || '无音轨';
}
function subtitles(m) {
    const tracks = m.probe?.subtitles;
    const embedded = Array.isArray(tracks) ? tracks.map(language).join('、') || '无' : '未知';
    const external = Array.isArray(m.external) ? m.external.join('\n') || '无' : '未知';
    return '内封 · ' + embedded + '\n外挂 · ' + external;
}
function evidence(m) {
    return [m.reason, ...m.evidence].filter(Boolean).join('\n') || '未提供';
}

// A shared attachment can bind several episodes to one decision. Compare like editions together.
function compare(parent, members, label) {
    const [first, ...others] = members.sort((a,b) => Number(b.role === 'primary') - Number(a.role === 'primary'));
    const table = add(parent, 'table', null, others.length ? '' : 'solo');
    table.setAttribute('aria-label', label + ' · 版本对比');
    const head = table.createTHead().insertRow();
    add(head, 'th', '原计划').scope = 'col';
    function column(member, index) {
        const th = add(head, 'th');
        th.scope = 'col';
        const text = roles[member.role] + (first.role !== 'primary' && others.length ? ' ' + index : '');
        add(th, 'span', text, 'tag ' + member.role);
    }
    column(first, 1);
    const body = table.createTBody();
    function show(other) {
        const pair = other ? [first, other] : [first];
        body.replaceChildren();
        function row(name, get, asPath = false) {
            const tr = body.insertRow();
            add(tr, 'th', name).scope = 'row';
            for (const member of pair) {
                const td = tr.insertCell(), value = get(member);
                if (asPath) path(td, value);
                else td.textContent = value;
            }
            return tr;
        }
        row('来源', m => m.source, true);
        row('时长', m => duration(m.probe || {}));
        row('视频', m => video(m.probe || {}));
        row('音轨', m => audio(m.probe || {}));
        row('字幕', subtitles);
        row('处置', m => statusText[m.status] || m.status);
        row('目标路径', m => m.target, true).className = 'targets';
        row('依据与冲突', evidence);
    }
    if (others.length > 1) {
        const th = add(head, 'th');
        th.scope = 'col';
        const select = add(th, 'select', null, 'variant');
        select.setAttribute('aria-label', label + ' · 切换对比文件');
        const offset = first.role === 'primary' ? 0 : 1;
        others.forEach((m, i) => {
            const option = new Option((i + 1 + offset) + ' / ' + (others.length + offset) + ' · ' + roles[m.role], i);
            option.title = m.source;
            select.add(option);
        });
        select.onchange = () => show(others[select.selectedIndex]);
    } else if (others.length) column(others[0], 2);
    show(others[0]);
}

function showGroup(group) {
    if (active) {
        active.row.classList.remove('active');
        active.button.removeAttribute('aria-current');
    }
    active = group;
    $('empty').hidden = !!group;
    $('detail').hidden = !group;
    $('members').replaceChildren();
    if (!group) {
        $('empty').textContent = groups.length ? '没有匹配的组，请重置筛选。' : '此计划没有可复核的组。';
        return;
    }
    group.row.classList.add('active');
    group.button.setAttribute('aria-current', 'true');
    $('work').textContent = group.title;
    const sets = new Map(), assets = [];
    for (const m of group.members) {
        if (m.role === 'attachment' || m.role === 'disc') {
            assets.push(m);
        } else {
            const key = m.label || group.label;
            if (!sets.has(key)) sets.set(key, []);
            sets.get(key).push(m);
        }
    }
    for (const [label, members] of sets) {
        if (sets.size > 1) add($('members'), 'h3', label);
        compare($('members'), members, label);
    }
    if (assets.length) {
        const details = add($('members'), 'details', null, 'assets');
        details.open = !sets.size || group.kind === 'conflict';
        add(details, 'summary', (group.kind === 'disc' ? '原盘文件' : '关联附件') + ' · ' + assets.length + ' 项');
        const list = add(details, 'ul');
        for (const m of assets) {
            const item = add(list, 'li');
            add(item, 'strong', (m.label || roles[m.role]) + ' · ' + (statusText[m.status] || m.status));
            path(add(item, 'p', '来源　'), m.source);
            path(add(item, 'p', '目标　'), m.target);
            add(item, 'p', evidence(m));
        }
    }
}
function updateCurrent() {
    if (!active) return;
    $('current').checked = selected.has(active.id);
    const state = currentState(active);
    const note = state === 'hold' ? '已暂缓，整组留在原位。下方为原计划' : states[state];
    $('caption').textContent = [active.label, kinds[active.kind], note].filter(Boolean).join(' · ');
}

function mark(items, checked) {
    for (const g of items) {
        if (checked) selected.add(g.id);
        else selected.delete(g.id);
        g.check.checked = checked;
    }
    updateSelection();
}
function checkBox(parent, name, items) {
    const label = add(parent, 'label');
    const box = add(label, 'input');
    box.type = 'checkbox';
    box.setAttribute('aria-label', name);
    box.onchange = () => mark(items.filter(g => !g.row.hidden), box.checked);
    return box;
}
const works = new Map();
for (const g of groups) {
    const key = g.work_id || g.id;
    if (!works.has(key)) works.set(key, []);
    works.get(key).push(g);
    g.search = normalized([g.title, g.work_id, g.label, ...g.members.flatMap(m =>
        [m.label, m.source, m.target, m.reason, ...m.evidence, ...m.external])].join('\n'));
}
for (const items of works.values()) {
    const work = add($('groups'), 'div', null, 'work');
    if (items.length > 1) checkBox(work, '勾选该作品筛选结果 · ' + items[0].title, items);
    add(work, 'strong', items[0].title);
    for (const g of items) {
        g.work = work;
        g.row = add($('groups'), 'div', null, 'group');
        g.row.dataset.group = g.id;
        g.check = checkBox(g.row, '勾选整组 · ' + g.title + ' · ' + g.label, [g]);
        g.button = add(g.row, 'button', g.label || kinds[g.kind]);
        g.button.type = 'button';
        g.button.setAttribute('aria-controls', 'comparison');
        g.button.setAttribute('aria-label', '查看 ' + g.title + ' · ' + g.label + ' · ' + kinds[g.kind]);
        add(g.button, 'small', kinds[g.kind] + ' · ' + g.members.length + ' 项');
        g.button.onclick = event => {
            showGroup(g);
            updateCurrent();
            if (small.matches || !event.detail) $('comparison').focus();
        };
        g.badge = add(g.row, 'span');
    }
}
function setCheck(box, count, total) {
    box.checked = total > 0 && count === total;
    box.indeterminate = count > 0 && count < total;
}
function updateSelection() {
    const count = visible.filter(g => selected.has(g.id)).length;
    setCheck($('all'), count, visible.length);
    for (const items of works.values()) {
        const check = items[0].work.querySelector('input');
        if (!check) continue;
        const matches = items.filter(g => !g.row.hidden);
        setCheck(check, matches.filter(g => selected.has(g.id)).length, matches.length);
    }
    const hidden = selected.size - count;
    $('selected').textContent = '已勾选 ' + selected.size + ' 组' + (hidden ? '（含隐藏 ' + hidden + ' 组）' : '');
    for (const id of ['uncheck','confirm','hold']) $(id).disabled = !selected.size;
    updateCurrent();
}
function filter() {
    const terms = normalized($('query').value.trim()).split(/\s+/);
    const kind = $('kind').value, decision = $('decision').value;
    visible = groups.filter(g => {
        const state = currentState(g);
        g.badge.className = 'state ' + state;
        g.badge.textContent = states[state];
        g.row.hidden = !!((kind && kind !== g.kind) || (decision && decision !== state) ||
            !terms.every(term => g.search.includes(term)));
        return !g.row.hidden;
    });
    for (const items of works.values()) items[0].work.hidden = items.every(g => g.row.hidden);
    $('count').textContent = visible.length + ' / ' + groups.length + ' 组';
    $('all').disabled = !visible.length;
    if (!active || active.row.hidden) showGroup(visible.find(g => g.kind === 'selection') || visible[0]);
    updateSelection();
}

// Undo one complete batch, including decisions for groups hidden by a filter.
function refresh() {
    const confirmed = [...decisions.values()].filter(d => d === 'confirm').length;
    const summary = '已确认 ' + confirmed + ' · 已暂缓 ' + (decisions.size - confirmed);
    $('totals').textContent = groups.length + ' 组 · ' + summary;
    const unchanged = groups.every(g => decisions.get(g.id) === actions[g.id]);
    $('undo').disabled = !undo.length;
    $('restore').disabled = $('export').disabled = unchanged;
    $('clear').disabled = !decisions.size;
    $('feedback').textContent = unchanged ? '决定与载入时一致，修改后可导出。' :
        decisions.size ? summary + '，导入后替换全部决定。' : '当前无决定，导入后将撤回全部决定。';
    filter();
}
function edit(items, next) {
    const previous = new Map();
    for (const g of items) {
        const value = next(g.id);
        if (decisions.get(g.id) === value) continue;
        previous.set(g.id, decisions.get(g.id));
        if (value) decisions.set(g.id, value);
        else decisions.delete(g.id);
    }
    if (previous.size) undo.push(previous);
    mark(groups, false);
    refresh();
}
$('plan').textContent = plan_id;
$('query').oninput = $('kind').onchange = $('decision').onchange = filter;
$('reset').onclick = () => {
    $('query').value = $('kind').value = $('decision').value = '';
    filter();
};
$('all').onchange = event => mark(visible, event.target.checked);
$('current').onchange = event => mark([active], event.target.checked);
$('back').onclick = () => active.button.focus();
$('uncheck').onclick = () => mark(groups, false);
for (const action of ['confirm','hold']) {
    $(action).onclick = () => edit(groups.filter(g => selected.has(g.id)), () => action);
}
$('clear').onclick = () => edit(groups, () => undefined);
$('restore').onclick = () => edit(groups, id => actions[id]);
$('undo').onclick = () => {
    for (const [id, value] of undo.pop()) {
        if (value) decisions.set(id, value);
        else decisions.delete(id);
    }
    refresh();
};
$('export').onclick = () => {
    const output = {schema:1, plan_id, actions:Object.fromEntries(decisions)};
    const url = URL.createObjectURL(new Blob([JSON.stringify(output)], {type:'application/json'}));
    const link = document.createElement('a');
    link.download = 'local.json';
    link.href = url;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    $('feedback').textContent = '已请求下载 local.json。请按导入说明重新生成预览。';
};
refresh();
"""
