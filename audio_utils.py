import os
import shutil
import subprocess
import tempfile
from typing import Optional, Tuple


def _pan_factors(pan: str) -> Tuple[float, float]:
    """返回左右声道系数，pan: left/center/right."""
    mapping = {
        "left": (1.0, 0.0),
        "center": (1.0, 1.0),
        "right": (0.0, 1.0),
    }
    return mapping.get(pan, (1.0, 1.0))


def build_filter(
    has_main: bool,
    has_sub: bool,
    main_volume: float,
    sub_volume: float,
    main_pan: str,
    sub_pan: str,
) -> str:
    """组装 ffmpeg filter_complex 字符串。"""
    parts = []
    main_tag = "m0"
    sub_tag = "s0"

    if has_main:
        l, r = _pan_factors(main_pan)
        parts.append(
            f"[0:a]aformat=channel_layouts=stereo,"
            f"volume={main_volume:.2f},"
            f"pan=stereo|c0={l:.2f}*c0|c1={r:.2f}*c1"
            f"[{main_tag}]"
        )
    if has_sub:
        l, r = _pan_factors(sub_pan)
        idx = 1 if has_main else 0
        parts.append(
            f"[{idx}:a]aformat=channel_layouts=stereo,"
            f"volume={sub_volume:.2f},"
            f"pan=stereo|c0={l:.2f}*c0|c1={r:.2f}*c1"
            f"[{sub_tag}]"
        )

    if has_main and has_sub:
        parts.append(f"[{main_tag}][{sub_tag}]amix=inputs=2:normalize=0:dropout_transition=0[mix]")
    elif has_main:
        parts.append(f"[{main_tag}]anullsink[mix]")
        parts[-1] = parts[-1].replace("anullsink", "anull")  # 直接输出主轨
    elif has_sub:
        parts.append(f"[{sub_tag}]anull[mix]")

    return ";".join(parts)


def run_ffmpeg(inputs: list, output: str, filter_chain: str, bitrate: Optional[str] = None) -> Tuple[bool, str]:
    """执行 ffmpeg，返回成功标记与日志。"""
    if shutil.which("ffmpeg") is None:
        return False, "未找到 ffmpeg，请先安装并加入 PATH"

    cmd = ["ffmpeg", "-y"]
    for path in inputs:
        cmd += ["-i", path]
    cmd += ["-filter_complex", filter_chain, "-map", "[mix]"]
    if bitrate:
        cmd += ["-b:a", bitrate]
    cmd.append(output)

    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        log = (res.stdout or b"").decode(errors="ignore") + (res.stderr or b"").decode(errors="ignore")
        return True, log
    except subprocess.CalledProcessError as exc:
        log = (exc.stdout or b"").decode(errors="ignore") + (exc.stderr or b"").decode(errors="ignore")
        return False, log


def mix_to_temp(
    main_path: Optional[str],
    sub_path: Optional[str],
    main_volume: float,
    sub_volume: float,
    main_pan: str,
    sub_pan: str,
) -> Tuple[bool, Optional[str], str]:
    """生成临时预览文件，返回 (成功, 路径, 日志)。"""
    has_main = bool(main_path)
    has_sub = bool(sub_path)
    if not (has_main or has_sub):
        return False, None, "请先选择主或副音频"

    filter_chain = build_filter(has_main, has_sub, main_volume, sub_volume, main_pan, sub_pan)
    tmp_fd, tmp_path = tempfile.mkstemp(suffix=".mp3")
    os.close(tmp_fd)

    inputs = [p for p in (main_path, sub_path) if p]
    ok, log = run_ffmpeg(inputs, tmp_path, filter_chain, bitrate="192k")
    if not ok:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        return False, None, log
    return True, tmp_path, log


def export_mix(
    main_path: Optional[str],
    sub_path: Optional[str],
    main_volume: float,
    sub_volume: float,
    main_pan: str,
    sub_pan: str,
    output_path: str,
    fmt: str,
) -> Tuple[bool, str]:
    """导出混音文件，fmt: mp3/wav."""
    has_main = bool(main_path)
    has_sub = bool(sub_path)
    if not (has_main or has_sub):
        return False, "请先选择主或副音频"

    bitrate = "320k" if fmt.lower() == "mp3" else None
    filter_chain = build_filter(has_main, has_sub, main_volume, sub_volume, main_pan, sub_pan)
    inputs = [p for p in (main_path, sub_path) if p]
    return run_ffmpeg(inputs, output_path, filter_chain, bitrate)
