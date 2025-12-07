import os
import re
from typing import List, Optional, Tuple

import pysubs2


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return f.read()


def _write_text(path: str, content: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


def _parse_lrc(path: str) -> List[Tuple[int, str]]:
    """返回 (开始毫秒, 文本) 列表。"""
    lines = _read_text(path).splitlines()
    cues = []
    for line in lines:
        tags = re.findall(r"\[(\d+):(\d+(?:\.\d+)?)\]", line)
        if not tags:
            continue
        text = re.sub(r"\[.*?\]", "", line).strip()
        for mm, ss in tags:
            start_ms = int(mm) * 60_000 + int(float(ss) * 1000)
            cues.append((start_ms, text))
    cues.sort(key=lambda x: x[0])
    return cues


def _lrc_time(ms: int) -> str:
    m, s_ms = divmod(ms, 60_000)
    s = s_ms / 1000
    return f"{int(m):02d}:{s:05.2f}"


def _ssa_from_lrc(path: str) -> pysubs2.SSAFile:
    cues = _parse_lrc(path)
    subs = pysubs2.SSAFile()
    for idx, (start, text) in enumerate(cues):
        end = cues[idx + 1][0] if idx + 1 < len(cues) else start + 2000
        subs.events.append(
            pysubs2.SSAEvent(
                start=start,
                end=end,
                text=text or "",
            )
        )
    return subs


def _ssa_to_lrc(subs: pysubs2.SSAFile) -> str:
    parts = []
    for ev in sorted(subs.events, key=lambda e: e.start):
        parts.append(f"[{_lrc_time(ev.start)}]{ev.text}")
    return "\n".join(parts)


def convert_subtitle(input_path: str, target_ext: str, output_path: Optional[str] = None) -> Tuple[bool, str, Optional[str]]:
    """
    将字幕转换到目标格式。target_ext: vtt/lrc/srt/ass。
    返回 (成功, 消息, 输出路径)。
    """
    target_ext = target_ext.lower().lstrip(".")
    if target_ext not in {"vtt", "lrc", "srt", "ass"}:
        return False, "目标格式仅支持 vtt/lrc/srt/ass", None

    if not os.path.exists(input_path):
        return False, "输入文件不存在", None

    base_dir, base_name = os.path.split(input_path)
    name_no_ext = os.path.splitext(base_name)[0]
    if not output_path:
        output_path = os.path.join(base_dir, f"{name_no_ext}_converted.{target_ext}")

    try:
        ext = os.path.splitext(input_path)[1].lower()
        if ext == ".lrc":
            subs = _ssa_from_lrc(input_path)
        else:
            subs = pysubs2.load(input_path)

        if target_ext == "lrc":
            content = _ssa_to_lrc(subs)
            _write_text(output_path, content)
        else:
            subs.save(output_path, format=target_ext)
    except Exception as exc:  # pylint: disable=broad-except
        return False, f"转换失败: {exc}", None

    return True, "转换完成", output_path
