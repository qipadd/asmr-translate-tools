import os
import shutil
import subprocess
import tempfile
from typing import Callable, Optional, Tuple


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


def _probe_duration_ms(path: str) -> Optional[int]:
    """获取音频时长（毫秒），失败返回 None。"""
    if not os.path.exists(path):
        return None
    if shutil.which("ffprobe") is None:
        return None
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=nw=1:nk=1",
        path,
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
    except subprocess.CalledProcessError:
        return None
    raw = (res.stdout or b"").decode(errors="ignore").strip()
    if not raw:
        return None
    try:
        return int(float(raw) * 1000)
    except ValueError:
        return None


def _max_duration_ms(paths: list[str]) -> Optional[int]:
    durations = []
    for path in paths:
        ms = _probe_duration_ms(path)
        if ms:
            durations.append(ms)
    return max(durations) if durations else None


def run_ffmpeg(
    inputs: list,
    output: str,
    filter_chain: str,
    bitrate: Optional[str] = None,
    cover_path: Optional[str] = None,
    progress_cb: Optional[Callable[[float], bool]] = None,
    ffmpeg_threads: Optional[int] = None,
    filter_threads: Optional[int] = None,
) -> Tuple[bool, str]:
    """执行 ffmpeg，返回成功标记与日志。"""
    if shutil.which("ffmpeg") is None:
        return False, "未找到 ffmpeg，请先安装并加入 PATH"

    cmd = ["ffmpeg", "-y"]
    if ffmpeg_threads:
        cmd += ["-threads", str(max(1, ffmpeg_threads))]
    if filter_threads:
        cmd += ["-filter_complex_threads", str(max(1, filter_threads))]
    for path in inputs:
        cmd += ["-i", path]
    if cover_path:
        cmd += ["-i", cover_path]
    cmd += ["-filter_complex", filter_chain, "-map", "[mix]"]
    if cover_path:
        cmd += [
            "-map",
            f"{len(inputs)}:v",
            "-disposition:v",
            "attached_pic",
            "-metadata:s:v",
            "title=Album cover",
            "-metadata:s:v",
            "comment=Cover (front)",
        ]
    if bitrate:
        cmd += ["-b:a", bitrate]
    if progress_cb:
        cmd += ["-progress", "pipe:1", "-nostats"]
    cmd.append(output)

    if not progress_cb:
        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
            log = (res.stdout or b"").decode(errors="ignore") + (res.stderr or b"").decode(errors="ignore")
            return True, _trim_log(log)
        except subprocess.CalledProcessError as exc:
            log = (exc.stdout or b"").decode(errors="ignore") + (exc.stderr or b"").decode(errors="ignore")
            return False, _trim_log(log)

    total_ms = _max_duration_ms(inputs) or 0
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    progress_ok = True
    if proc.stdout:
        for line in proc.stdout:
            line = line.strip()
            if line.startswith("out_time_ms="):
                raw = line.split("=", 1)[-1].strip()
                try:
                    elapsed = int(raw)
                except ValueError:
                    continue
                if total_ms > 0:
                    progress = min(elapsed / total_ms, 1.0)
                else:
                    progress = 0.0
                progress_ok = progress_cb(progress)
                if not progress_ok:
                    proc.terminate()
                    break
            elif line.startswith("progress=end"):
                progress_cb(1.0)
    stdout = proc.stdout.read() if proc.stdout else ""
    stderr = proc.stderr.read() if proc.stderr else ""
    proc.wait()
    log = (stdout or "") + (stderr or "")
    if proc.returncode != 0 or not progress_ok:
        return False, _trim_log(log) or "导出失败"
    return True, _trim_log(log)


def mix_to_temp(
    main_path: Optional[str],
    sub_path: Optional[str],
    main_volume: float,
    sub_volume: float,
    main_pan: str,
    sub_pan: str,
    progress_cb: Optional[Callable[[float], bool]] = None,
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
    ok, log = run_ffmpeg(
        inputs,
        tmp_path,
        filter_chain,
        bitrate="192k",
        progress_cb=progress_cb,
    )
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
    cover_path: Optional[str] = None,
    progress_cb: Optional[Callable[[float], bool]] = None,
    ffmpeg_threads: Optional[int] = None,
    filter_threads: Optional[int] = None,
) -> Tuple[bool, str]:
    """导出混音文件，fmt: mp3/wav."""
    has_main = bool(main_path)
    has_sub = bool(sub_path)
    if not (has_main or has_sub):
        return False, "请先选择主或副音频"

    bitrate = "320k" if fmt.lower() == "mp3" else None
    filter_chain = build_filter(has_main, has_sub, main_volume, sub_volume, main_pan, sub_pan)
    inputs = [p for p in (main_path, sub_path) if p]
    return run_ffmpeg(
        inputs,
        output_path,
        filter_chain,
        bitrate,
        cover_path,
        progress_cb,
        ffmpeg_threads=ffmpeg_threads,
        filter_threads=filter_threads,
    )


def _trim_log(log: str, limit: int = 8000) -> str:
    if not log:
        return log
    if len(log) <= limit:
        return log
    return log[-limit:]
