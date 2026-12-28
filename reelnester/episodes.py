"""Evidence for episode numbers. Never fill a gap or guess release order."""

from collections import defaultdict
from dataclasses import dataclass
from enum import Enum, StrEnum, auto

from . import companions, orders
from .catalog import title_key
from .signals import Signal


class Fit(Enum):
    AGREES = auto()
    CONFLICTS = auto()
    UNKNOWN = auto()


class Missing(StrEnum):
    """Unavailable data cannot eliminate a competing identity."""

    WORK = "TMDB 作品详情不可用"
    EXTERNAL = "TMDB 外部标识不全"
    YEAR = "TMDB 缺少年份"
    SEASON = "无法唯一确认季号"
    TABLE = "TMDB 分集数据不全"
    CONFLICT = "季目录与文件冲突，缺少充分佐证"


@dataclass(frozen=True)
class Episode:
    season: int
    number: int
    count: int
    ident: int
    name: str
    en: str
    proof: tuple[str, ...]


def _delta_seconds(sig, item):
    seconds = sig.stream.get("seconds")
    if not seconds or not item or not item.get("runtime"):
        return None
    return abs(seconds - item["runtime"] * 60)


def _cohort(sig):
    return sig.folder, sig.key, sig.season


def _order_proof(mapping):
    return (
        f"发行顺序 {mapping['order']}，{mapping['source']}，原编号 {mapping['from']} → "
        f"TMDB S{mapping['season']:02}E{mapping['episode']:02}，表列分集 ID {mapping['episode_id']}"
    )


def _episode_conflict(sig, work, item, mapping, proof):
    nfo = sig.ep_nfo
    if mapping and mapping["episode_id"] != item["id"]:
        return "发行顺序表与 TMDB 分集 ID 冲突"
    if mapping and any(k in nfo and nfo[k] != mapping[k] for k in ("season", "episode")):
        return "分集 NFO 与映射季集号冲突"
    if nfo.get("tmdb") and nfo["tmdb"] != item["id"]:
        return "分集 NFO 的 TMDB 编号冲突"
    if nfo.get("year") and item.get("year") and str(nfo["year"]) != str(item["year"]):
        return "分集 NFO 年份冲突"
    titles = {title_key(nfo[k]) for k in ("title", "originaltitle") if nfo.get(k)}
    names = {title_key(item[k]) for k in ("name", "en") if item.get(k)}
    if not titles or not names or titles & names:
        return ""
    # Retain the ordinary translated-title exception only when the attachment can follow.
    if (
        not mapping
        and sig.unique_sidecar
        and not nfo.get("tmdb")
        and not nfo.get("showtitle")
        and all(nfo.get(k) == item[k] for k in ("season", "episode"))
    ):
        media = dict(
            id=work["id"],
            episode_id=item["id"],
            season=item["season"],
            episode=item["episode"],
            stream=sig.stream,
        )
        if detail := companions.stream_proof(nfo, media):
            proof.append(detail)
            return ""
    return "分集 NFO 标题冲突"


class Episodes:
    """Compare independent release groups in a shared immutable season index."""

    def __init__(self, signals, facts):
        self.orders = facts.get("orders", [])
        orders.check_orders(self.orders)
        self.seasons = {}
        for key, items in facts["seasons"].items():
            table = {e["episode"]: e for e in items}
            if len(table) == len(items) == len({e["id"] for e in items}) and all(
                str(e["season"]) == key.partition("/")[2] for e in items
            ):
                self.seasons[key] = table
        self.groups = defaultdict(list)
        self.profiles = {}
        for sig in signals.values():
            if (
                sig.kind == "tv"
                and sig.episode
                and not sig.conflicts
                and not orders.applies(sig, self.orders)
                and sig.path not in facts["corrections"]
            ):
                self.groups[_cohort(sig)].append(sig)

    def _table(self, work, season):
        count = work["seasons"].get(str(season), 0)
        table = self.seasons.get(f"{work['id']}/{season}", {})
        if len(table) != count or set(table) != set(range(1, count + 1)):
            return {}
        return table

    def _compare(self, sig, work, season):
        group = self.groups[_cohort(sig)]
        numbers = {s.episode for s in group}
        if len(numbers) < 4:
            return Fit.UNKNOWN
        if max(numbers) > work["seasons"].get(str(season), 0):
            return Fit.CONFLICTS
        table = self._table(work, season)
        deltas = [_delta_seconds(s, table.get(s.episode)) for s in group]
        if None in deltas:
            return Fit.UNKNOWN
        if max(deltas) <= 3 * 60:
            return Fit.AGREES
        if max(deltas) > 6 * 60 or sum(d > 3 * 60 for d in deltas) >= 2:
            return Fit.CONFLICTS
        return Fit.UNKNOWN

    def profile(self, sig, work, season):
        if orders.applies(sig, self.orders):
            return Fit.UNKNOWN
        key = (_cohort(sig), work["id"], season)
        if key not in self.profiles:
            self.profiles[key] = self._compare(sig, work, season)
        return self.profiles[key]

    def _infer(self, sig, work):
        seasons = [int(s) for s, n in work["seasons"].items() if int(s) > 0 and n > 0]
        if len(seasons) == 1:
            return seasons[0], "唯一有分集的常规季"
        fits = {s: self.profile(sig, work, s) for s in seasons}
        matches = [s for s, v in fits.items() if v is Fit.AGREES]
        if Fit.UNKNOWN in fits.values() or len(matches) != 1:
            return None, Missing.SEASON
        return matches[0], "同组至少四个集号，逐集时长误差均不超过 3 分钟，其他季不符"

    def review_evidence(self, sig, work, reason, ref=None):
        """Show conflicting observations without using them to renumber an episode."""
        lines = [f"TMDB tv/{work['id']} · {work['name']} ({work['year']})"]
        if orders.applies(sig, self.orders):
            mapping, _ = orders.lookup(sig, work["id"], self.orders)
            if not mapping:
                return ()
            lines.append(_order_proof(mapping))
            season, number = mapping["season"], mapping["episode"]
        else:
            if reason not in (Missing.CONFLICT, "分集时长不符") and not reason.startswith("分集 NFO"):
                return ()
            season = ref["season"] if ref else sig.season
            number = ref["episode"] if ref else sig.episode
        if season is None:
            season, _ = self._infer(sig, work)
        if season is None or not number:
            return ()
        if seconds := sig.stream.get("seconds"):
            lines.append(f"文件实测 {seconds} 秒")
        sources = [("校正记录" if ref else "待核编号", season)]
        if reason == Missing.CONFLICT:
            sources.extend(("季目录", s) for s in sorted(sig.competing_seasons))
        for label, candidate in sources:
            code = f"{label} S{candidate:02}E{number:02}"
            item = self._table(work, candidate).get(number)
            if item:
                titles = dict.fromkeys(item[k] for k in ("name", "en") if item.get(k))
                runtime = item.get("runtime")
                detail = f"分集 ID {item['id']}"
                if titles:
                    detail += f"《{' / '.join(titles)}》"
                if item.get("year"):
                    detail += f"，分集年份 {item['year']}"
                if runtime:
                    detail += f"，TMDB {runtime} 分钟"
            elif number > work["seasons"].get(str(candidate), 0):
                detail = "超出 TMDB 已登记集数"
            else:
                detail = "缺少完整分集表"
            lines.append(f"{code}，{detail}")
        return tuple(lines)

    def verify(self, sig: Signal, work: dict, ref=None):
        proof = []
        mapping = None
        if orders.applies(sig, self.orders):
            if ref:
                return None, "发行顺序与逐文件更正需分别核实"
            mapping, why = orders.lookup(sig, work["id"], self.orders)
            if not mapping:
                return None, why
            season, number = mapping["season"], mapping["episode"]
            proof.append(_order_proof(mapping))
        else:
            season = ref["season"] if ref else sig.season
            number = ref["episode"] if ref else sig.episode
        if not number:
            return None, "集号缺失或为零"
        if season is None:
            season, why = self._infer(sig, work)
            if season is None:
                return None, why
            proof.append(why)
        count = work["seasons"].get(str(season), 0)
        if number > count:
            if not ref and any(number <= work["seasons"].get(str(s), 0) for s in sig.competing_seasons):
                return None, Missing.CONFLICT
            return None, "季集号超出 TMDB 范围"
        table = self._table(work, season)
        if number not in table:
            return None, Missing.TABLE
        item = table[number]
        if why := _episode_conflict(sig, work, item, mapping, proof):
            return None, why
        if not ref and sig.competing_seasons:
            if (
                not sig.file_names
                or self.profile(sig, work, season) is not Fit.AGREES
                or any(self.profile(sig, work, n) is not Fit.CONFLICTS for n in sig.competing_seasons)
            ):
                return None, Missing.CONFLICT
            proof.append("文件季号与同组逐集时长一致，已排除目录季号")
        delta = _delta_seconds(sig, item)
        if delta is not None:
            # Probes report whole seconds. Keep the inclusive cutoff exact.
            if delta > max(4 * 60, item["runtime"] * 60 * 12 // 100):
                return None, "分集时长不符"
            proof.append(f"实测 {sig.stream['seconds']} 秒，TMDB {item['runtime']} 分钟")
        proof.append(f"S{season:02}E{number:02}，分集 ID {item['id']}，全季 {count} 集")
        return Episode(
            season, number, count, item["id"], item.get("name", ""), item.get("en", ""), tuple(proof)
        ), ""
