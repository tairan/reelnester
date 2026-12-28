"""Reasons and manual follow-up for archive observations. Never execution actions."""

# Risk reflects the cost of acting on incomplete evidence. No finding authorizes a change.
_ADVICE = {
    "unreadable": ("P0", "无法读取", "保留现场，先检查权限、存储和备份，再复核原件。"),
    "suspected_truncation": ("P0", "疑似截断", "先保全原件，核对剪辑版本和备份时长，用点名解码复核。"),
    "decode_error": ("P0", "解码错误", "保留原件与备份，用另一解码器核实出错位置。"),
    "cross_work": ("P1", "作品混入", "比对目录、文件的作品标识和实际片头，确认后重新生成整理预览。"),
    "episode_mismatch": ("P1", "季集错位", "核对播出顺序、发行顺序和同名 NFO，人工确认后重新预览。"),
    "missing_episode": (
        "P1",
        "已播出但未找到",
        "先排查合并集、其他版本和待确认区，再核实是否需要补齐。",
    ),
    "wrong_resolution": ("P1", "清晰度标记不符", "核实视频尺寸、画幅和裁边后，检查文件名中的标记。"),
    "orphan_attachment": ("P2", "无主附件", "保留附件，按文件名、语言和发行版本核对归属。"),
    "residual_directory": ("P2", "残留目录", "检查隐藏项及媒体服务器约定，确认目录是否需要保留。"),
    "unreleased": ("P2", "尚未播出", "无需补集，待首播日过后再审计。"),
    "date_unknown": ("P2", "播出日期待核实", "核对首播日和时区，资料更新后再审计。"),
    "identity_unknown": ("P2", "作品待核实", "核对作品目录和同范围 NFO，补全离线资料后复查。"),
    "season_unknown": ("P2", "季资料不足", "核实季归属和完整分集表后复查。"),
    "episode_unknown": ("P2", "分集待核实", "核对季集编号、同名 NFO 和发行顺序。"),
    "resolution_unknown": ("P2", "清晰度未核实", "检查标记和视频轨，确认实际画面尺寸。"),
    "probe_unavailable": ("P2", "文件头未测", "检查本地镜像和 ffprobe 后重试。"),
    "decode_unavailable": ("P2", "深度解码未测", "检查本地镜像、FFmpeg 和时间限制后重试。"),
    "changed": ("P1", "文件已变化", "暂停写入，等待文件稳定后重试。"),
    "special_file": ("P2", "特殊节点未检查", "核实链接或设备用途，审计不会跟随链接。"),
}

INCOMPLETE = {
    "unreadable",
    "date_unknown",
    "identity_unknown",
    "season_unknown",
    "episode_unknown",
    "resolution_unknown",
    "probe_unavailable",
    "decode_unavailable",
    "changed",
    "special_file",
}


def finding(code, path, *evidence, **context):
    risk, title, _ = _ADVICE[code]
    return dict(code=code, path=str(path), evidence=list(evidence), risk=risk, title=title, **context)


def advice(item):
    return _ADVICE[item["code"]][2]
