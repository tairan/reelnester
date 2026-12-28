"""Independent holdout labels. Never pass these records to the planner.

The intended airing survives incomplete evidence. An empty hold means the
archive should be automatic. Every other object must stay unassigned and
reviewable, including the network, offline miss and genuine empty response.
"""

from typing import NamedTuple


class Truth(NamedTuple):
    stratum: str
    work: int
    episodes: tuple[tuple[int, int, int], ...] = ()  # season, number, canonical episode ID
    hold: str = ""


# Release identities are independent of online availability and search order.
TITLES = {
    7831: ("movie", "雁桥织历", "1977"),
    7845: ("movie", "雁桥织历", "2024"),
    7893: ("movie", "Opal Sundial", "2011"),
    8653: ("tv", "粉蕊图志", "2017"),
    8687: ("tv", "琉璃邮戳", "2020"),
}

LABELS = {
    "q01": Truth("remake", 7831),
    "q02": Truth("remake", 7845),
    "q03": Truth("remake", 7831, hold="ambiguous"),
    "q04": Truth("external-id", 7845),
    "q05": Truth("external-id", 7831, hold="conflict"),
    "q06": Truth("external-id", 7845),
    "q07": Truth("aired", 8653, ((2, 3, 99237),)),
    "q08": Truth("bilingual", 8653, ((2, 2, 99201),)),
    "q09": Truth("episode-nfo", 8653, ((1, 2, 99018),)),
    "q10": Truth("aired", 8653, ((1, 2, 99018),), "conflict"),
    "q11": Truth("episode-nfo", 8687, ((1, 2, 99364),), "conflict"),
    "q12": Truth("special", 8653, ((0, 2, 99179),)),
    "q13": Truth("special", 8653, ((0, 1, 99172),), "ambiguous"),
    "q14": Truth("special", 8653, ((0, 1, 99172),), "conflict"),
    "q15": Truth("merged", 8687, ((1, 1, 99362), (1, 2, 99364)), "merged"),
    "q16": Truth("merged", 8653, ((2, 2, 99201), (2, 3, 99237)), "merged"),
    "q17": Truth("dvd", 8653, ((1, 3, 99060),)),
    "q18": Truth("dvd", 8653, ((1, 3, 99060),), "unverified-order"),
    "q19": Truth("absolute", 8653, ((2, 1, 99215),)),
    "q20": Truth("absolute", 8653, ((2, 1, 99215),), "unverified-order"),
    # An alternate capture of episode one, not the missing slot.
    "q21": Truth("gap", 8687, ((1, 1, 99362),), "ambiguous"),
    "q22": Truth("provider", 8687, ((1, 2, 99364),), "network"),
    "q23": Truth("provider", 8687, ((1, 2, 99364),), "miss"),
    "q24": Truth("provider", 7893, hold="empty"),
    "q25": Truth("provider", 8687, ((1, 2, 99364),)),
    "q26": Truth("episode-nfo", 8653, ((1, 2, 99018),), "conflict"),
    "q27": Truth("aired", 8653, ((1, 2, 99018),), "duration"),
    "q28": Truth("bilingual", 8687, ((1, 2, 99364),), "conflict"),
}
