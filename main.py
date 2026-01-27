import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, QThread, QUrl, Qt, Signal
from PySide6.QtGui import QAction, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSlider,
    QStatusBar,
    QVBoxLayout,
    QWidget,
    QPlainTextEdit,
)

from audio_utils import export_mix, mix_to_temp
from subtitle_converter import convert_subtitle


PAN_MAP = {"左": "left", "中": "center", "右": "right"}


def _resolve_ffmpeg_threads(parallel: int | None = None) -> int:
    env_value = os.getenv("ASMR_FFMPEG_THREADS")
    if env_value:
        try:
            return max(1, int(env_value))
        except ValueError:
            pass
    cpu_count = os.cpu_count() or 2
    if parallel:
        return max(1, cpu_count // max(1, parallel))
    return max(1, cpu_count)


def _resolve_filter_threads(parallel: int | None = None) -> int:
    env_value = os.getenv("ASMR_FFMPEG_FILTER_THREADS")
    if env_value:
        try:
            return max(1, int(env_value))
        except ValueError:
            pass
    return _resolve_ffmpeg_threads(parallel)


class ExportWorker(QObject):
    progress = Signal(str)
    finished = Signal(bool, str, str)

    def __init__(
        self,
        main_path: str | None,
        sub_path: str | None,
        main_volume: float,
        sub_volume: float,
        main_pan: str,
        sub_pan: str,
        output_path: str,
        fmt: str,
        cover_path: str | None,
    ) -> None:
        super().__init__()
        self.main_path = main_path
        self.sub_path = sub_path
        self.main_volume = main_volume
        self.sub_volume = sub_volume
        self.main_pan = main_pan
        self.sub_pan = sub_pan
        self.output_path = output_path
        self.fmt = fmt
        self.cover_path = cover_path
        self.ffmpeg_threads = _resolve_ffmpeg_threads()
        self.filter_threads = _resolve_filter_threads()

    def run(self) -> None:
        self.progress.emit(f"开始导出: {Path(self.output_path).name}")

        last_percent = -1
        last_emit = 0.0

        def update_progress(value: float) -> bool:
            nonlocal last_percent, last_emit
            percent = int(value * 100)
            now = time.monotonic()
            if percent == last_percent:
                return True
            if percent == 100 or percent - last_percent >= 5 or (now - last_emit) > 1.0:
                self.progress.emit(f"{Path(self.output_path).name} {percent}%")
                last_percent = percent
                last_emit = now
            return True

        ok, log = export_mix(
            self.main_path,
            self.sub_path,
            self.main_volume,
            self.sub_volume,
            self.main_pan,
            self.sub_pan,
            self.output_path,
            self.fmt,
            cover_path=self.cover_path,
            progress_cb=update_progress,
            ffmpeg_threads=self.ffmpeg_threads,
            filter_threads=self.filter_threads,
        )
        if ok:
            self.progress.emit(f"导出完成: {Path(self.output_path).name}")
        else:
            self.progress.emit(f"导出失败: {Path(self.output_path).name}")
        self.finished.emit(ok, log, self.output_path)


class PreviewWorker(QObject):
    finished = Signal(bool, str, str)

    def __init__(
        self,
        main_path: str | None,
        sub_path: str | None,
        main_volume: float,
        sub_volume: float,
        main_pan: str,
        sub_pan: str,
    ) -> None:
        super().__init__()
        self.main_path = main_path
        self.sub_path = sub_path
        self.main_volume = main_volume
        self.sub_volume = sub_volume
        self.main_pan = main_pan
        self.sub_pan = sub_pan

    def run(self) -> None:
        ok, tmp_path, log = mix_to_temp(
            self.main_path,
            self.sub_path,
            self.main_volume,
            self.sub_volume,
            self.main_pan,
            self.sub_pan,
        )
        self.finished.emit(ok, tmp_path or "", log)


class BatchWorker(QObject):
    progress = Signal(str)
    finished = Signal(int, int)

    def __init__(
        self,
        pairs: list[tuple[str, str]],
        output_dir: str,
        name_suffix: str,
        fmt: str,
        main_volume: float,
        sub_volume: float,
        main_pan: str,
        sub_pan: str,
        cover_path: str | None,
        parallel: int,
    ) -> None:
        super().__init__()
        self.pairs = pairs
        self.output_dir = output_dir
        self.name_suffix = name_suffix
        self.fmt = fmt
        self.main_volume = main_volume
        self.sub_volume = sub_volume
        self.main_pan = main_pan
        self.sub_pan = sub_pan
        self.cover_path = cover_path
        self.parallel = max(1, parallel)
        self.ffmpeg_threads = _resolve_ffmpeg_threads(self.parallel)
        self.filter_threads = _resolve_filter_threads(self.parallel)

    def _run_one(self, idx: int, main_path: str, sub_path: str, total: int) -> bool:
        base_name = Path(main_path).stem
        output_path = os.path.join(self.output_dir, f"{base_name}_{self.name_suffix}.{self.fmt}")
        last_percent = -1
        last_emit = 0.0

        def update_progress(value: float) -> bool:
            nonlocal last_percent, last_emit
            percent = int(value * 100)
            now = time.monotonic()
            if percent == last_percent:
                return True
            if percent == 100 or percent - last_percent >= 5 or (now - last_emit) > 1.0:
                self.progress.emit(
                    f"[{idx + 1}/{total}] {Path(output_path).name} {percent}%"
                )
                last_percent = percent
                last_emit = now
            return True

        self.progress.emit(f"[{idx + 1}/{total}] 开始: {Path(output_path).name}")
        ok, log = export_mix(
            main_path,
            sub_path,
            self.main_volume,
            self.sub_volume,
            self.main_pan,
            self.sub_pan,
            output_path,
            self.fmt,
            cover_path=self.cover_path,
            progress_cb=update_progress,
            ffmpeg_threads=self.ffmpeg_threads,
            filter_threads=self.filter_threads,
        )
        if ok:
            self.progress.emit(f"[{idx + 1}/{total}] 完成: {Path(output_path).name}")
        else:
            self.progress.emit(f"[{idx + 1}/{total}] 失败: {Path(output_path).name} -> {log}")
        return ok

    def run(self) -> None:
        total = len(self.pairs)
        if total == 0:
            self.finished.emit(0, 0)
            return
        success = 0
        self.progress.emit(
            f"批量并行: {self.parallel} | ffmpeg 线程: {self.ffmpeg_threads} | 滤镜线程: {self.filter_threads}"
        )
        with ThreadPoolExecutor(max_workers=self.parallel) as executor:
            in_flight: dict = {}
            iterator = iter(enumerate(self.pairs))

            def submit_next() -> None:
                try:
                    idx, (main_path, sub_path) = next(iterator)
                except StopIteration:
                    return
                future = executor.submit(self._run_one, idx, main_path, sub_path, total)
                in_flight[future] = idx

            for _ in range(min(self.parallel, total)):
                submit_next()

            while in_flight:
                for future in as_completed(list(in_flight)):
                    in_flight.pop(future, None)
                    try:
                        if future.result():
                            success += 1
                    except Exception as exc:  # noqa: BLE001
                        self.progress.emit(f"批量任务异常: {exc}")
                    submit_next()
        self.finished.emit(success, total)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("ASMR 混音与字幕转换")
        self.resize(960, 640)

        self.main_audio_path: str | None = None
        self.sub_audio_path: str | None = None
        self.preview_temp: str | None = None
        self.cover_path: str | None = None
        self.batch_main_files: list[str] = []
        self.batch_sub_files: list[str] = []
        self.batch_subtitle_files: list[str] = []
        self.settings = QSettings("asmr-mix-tools", "asmr-mix-tools")
        self.preview_thread: QThread | None = None
        self.export_thread: QThread | None = None
        self.batch_thread: QThread | None = None
        self.console_log_path: str | None = None
        self.console_process: subprocess.Popen | None = None

        self.player = QMediaPlayer()
        self.audio_out = QAudioOutput()
        self.player.setAudioOutput(self.audio_out)
        self._duration_ms = 0
        self._slider_user_dragging = False

        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(10)

        layout.addWidget(self._build_cover_panel())
        layout.addWidget(self._build_audio_panel("主音频", is_main=True))
        layout.addWidget(self._build_audio_panel("副音频", is_main=False))
        layout.addLayout(self._build_preview_controls())
        layout.addWidget(self._build_export_panel())
        layout.addWidget(self._build_batch_panel())
        layout.addWidget(self._build_subtitle_panel())
        layout.addWidget(self._build_log_panel())

        self.player.positionChanged.connect(self._on_position_changed)
        self.player.durationChanged.connect(self._on_duration_changed)
        self.status = QStatusBar()
        self.setStatusBar(self.status)
        self.status.showMessage("就绪")

        self.setCentralWidget(container)
        self._init_menu()

    def _init_menu(self) -> None:
        quit_action = QAction("退出", self)
        quit_action.triggered.connect(QApplication.instance().quit)
        self.menuBar().addAction(quit_action)

    def _build_cover_panel(self) -> QGroupBox:
        box = QGroupBox("封面（MP3 可用）")
        layout = QHBoxLayout(box)
        layout.setSpacing(12)

        self.cover_preview = QLabel("未选择封面")
        self.cover_preview.setStyleSheet("color: gray;")
        self.cover_preview.setFixedSize(120, 120)
        self.cover_preview.setAlignment(Qt.AlignCenter)
        self.cover_preview.setStyleSheet("border: 1px dashed #aaa; color: gray;")

        btn_choose = QPushButton("选择图片")
        btn_choose.clicked.connect(self._select_cover)

        layout.addWidget(self.cover_preview)
        layout.addWidget(btn_choose)
        layout.addStretch()
        return box

    def _build_audio_panel(self, title: str, is_main: bool) -> QGroupBox:
        box = QGroupBox(title)
        grid = QGridLayout(box)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)

        path_label = QLabel("未选择")
        path_label.setStyleSheet("color: gray;")
        btn_choose = QPushButton("选择音频")
        btn_choose.clicked.connect(lambda: self._select_audio(is_main, path_label))

        volume_slider = QSlider(Qt.Horizontal)
        volume_slider.setRange(0, 200)
        volume_slider.setValue(100)
        volume_label = QLabel("音量 100%")
        volume_slider.valueChanged.connect(
            lambda v: volume_label.setText(f"音量 {v}%")
        )

        pan_combo = QComboBox()
        pan_combo.addItems(list(PAN_MAP.keys()))

        grid.addWidget(QLabel("文件"), 0, 0)
        grid.addWidget(path_label, 0, 1)
        grid.addWidget(btn_choose, 0, 2)
        grid.addWidget(volume_label, 1, 0)
        grid.addWidget(volume_slider, 1, 1, 1, 2)
        grid.addWidget(QLabel("声道"), 2, 0)
        grid.addWidget(pan_combo, 2, 1)

        if is_main:
            self.main_path_label = path_label
            self.main_volume_slider = volume_slider
            self.main_pan_combo = pan_combo
        else:
            self.sub_path_label = path_label
            self.sub_volume_slider = volume_slider
            self.sub_pan_combo = pan_combo

        return box

    def _build_preview_controls(self) -> QHBoxLayout:
        layout = QHBoxLayout()
        layout.setSpacing(12)

        self.position_slider = QSlider(Qt.Horizontal)
        self.position_slider.setRange(0, 0)
        self.position_slider.sliderPressed.connect(self._on_slider_pressed)
        self.position_slider.sliderReleased.connect(self._on_slider_released)
        self.position_slider.sliderMoved.connect(self._on_slider_moved)

        self.time_label = QLabel("00:00 / 00:00")
        self.time_label.setMinimumWidth(110)
        self.time_label.setAlignment(Qt.AlignCenter)

        layout.addWidget(QLabel("进度"))
        layout.addWidget(self.position_slider, 1)
        layout.addWidget(self.time_label)
        self.preview_button = QPushButton("试听混音")
        btn_stop = QPushButton("停止")
        self.preview_button.clicked.connect(self.handle_preview)
        btn_stop.clicked.connect(self.stop_preview)
        layout.addWidget(self.preview_button)
        layout.addWidget(btn_stop)
        layout.addStretch()
        return layout

    def _build_export_panel(self) -> QGroupBox:
        box = QGroupBox("导出音频")
        grid = QGridLayout(box)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)

        self.output_name = QLineEdit("asmr_mix")
        self.output_format = QComboBox()
        self.output_format.addItems(["mp3", "wav"])

        self.output_dir_label = QLabel(str(Path.home()))
        self.output_dir_label.setStyleSheet("color: gray;")
        btn_dir = QPushButton("选择目录")
        btn_dir.clicked.connect(self._select_output_dir)

        self.export_button = QPushButton("导出文件")
        self.export_button.clicked.connect(self.handle_export)

        grid.addWidget(QLabel("文件名"), 0, 0)
        grid.addWidget(self.output_name, 0, 1)
        grid.addWidget(QLabel("格式"), 0, 2)
        grid.addWidget(self.output_format, 0, 3)
        grid.addWidget(QLabel("输出目录"), 1, 0)
        grid.addWidget(self.output_dir_label, 1, 1, 1, 2)
        grid.addWidget(btn_dir, 1, 3)
        grid.addWidget(self.export_button, 2, 0, 1, 4)
        return box

    def _build_batch_panel(self) -> QGroupBox:
        box = QGroupBox("批量混音")
        grid = QGridLayout(box)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)

        self.batch_mode_checkbox = QCheckBox("启用批量模式")
        self.batch_mode_checkbox.setChecked(False)

        self.batch_parallel_combo = QComboBox()
        max_parallel = max(1, min(os.cpu_count() or 2, 8))
        for i in range(1, max_parallel + 1):
            self.batch_parallel_combo.addItem(str(i))
        default_parallel = min(2, max_parallel)
        self.batch_parallel_combo.setCurrentText(str(default_parallel))

        btn_main = QPushButton("批量选择主音频")
        btn_main.clicked.connect(self._select_main_batch)
        self.batch_main_label = QLabel("未选择")
        self.batch_main_label.setStyleSheet("color: gray;")

        btn_sub = QPushButton("批量选择副音频")
        btn_sub.clicked.connect(self._select_sub_batch)
        self.batch_sub_label = QLabel("未选择")
        self.batch_sub_label.setStyleSheet("color: gray;")

        grid.addWidget(self.batch_mode_checkbox, 0, 0, 1, 2)
        grid.addWidget(QLabel("并行任务"), 1, 0)
        grid.addWidget(self.batch_parallel_combo, 1, 1)
        grid.addWidget(btn_main, 2, 0)
        grid.addWidget(self.batch_main_label, 2, 1, 1, 3)
        grid.addWidget(btn_sub, 3, 0)
        grid.addWidget(self.batch_sub_label, 3, 1, 1, 3)
        return box

    def _build_subtitle_panel(self) -> QGroupBox:
        box = QGroupBox("字幕格式转换")
        grid = QGridLayout(box)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)

        self.sub_input_label = QLabel("未选择")
        self.sub_input_label.setStyleSheet("color: gray;")
        btn_input = QPushButton("选择字幕")
        btn_input.clicked.connect(self._select_subtitle)

        self.sub_target_combo = QComboBox()
        self.sub_target_combo.addItems(["vtt", "lrc", "srt", "ass"])

        btn_convert = QPushButton("转换")
        btn_convert.clicked.connect(self.handle_subtitle_convert)

        btn_batch = QPushButton("批量选择字幕")
        btn_batch.clicked.connect(self._select_subtitle_batch)
        self.sub_batch_label = QLabel("未选择")
        self.sub_batch_label.setStyleSheet("color: gray;")

        self.sub_output_label = QLabel("")
        self.sub_output_label.setStyleSheet("color: gray;")

        grid.addWidget(QLabel("输入文件"), 0, 0)
        grid.addWidget(self.sub_input_label, 0, 1, 1, 2)
        grid.addWidget(btn_input, 0, 3)
        grid.addWidget(QLabel("批量字幕"), 1, 0)
        grid.addWidget(self.sub_batch_label, 1, 1, 1, 2)
        grid.addWidget(btn_batch, 1, 3)
        grid.addWidget(QLabel("目标格式"), 2, 0)
        grid.addWidget(self.sub_target_combo, 2, 1)
        grid.addWidget(btn_convert, 2, 3)
        grid.addWidget(QLabel("输出路径"), 3, 0)
        grid.addWidget(self.sub_output_label, 3, 1, 1, 3)
        return box

    def _build_log_panel(self) -> QWidget:
        box = QGroupBox("日志")
        vbox = QVBoxLayout(box)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        vbox.addWidget(self.log_view)
        return box

    def _select_audio(self, is_main: bool, label: QLabel) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择音频", "", "音频文件 (*.mp3 *.wav *.flac *.m4a *.aac)")
        if not path:
            return
        label.setText(path)
        label.setStyleSheet("color: black;")
        if is_main:
            self.main_audio_path = path
        else:
            self.sub_audio_path = path
        self._log(f"{'主' if is_main else '副'}音频已选择: {path}")

    def _select_main_batch(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "批量选择主音频", "", "音频文件 (*.mp3 *.wav *.flac *.m4a *.aac)")
        if not paths:
            return
        self.batch_main_files = self._sort_by_prefix(paths)
        self.batch_main_label.setText(f"已选择 {len(paths)} 个主音频")
        self.batch_main_label.setStyleSheet("color: black;")
        self._log(f"主音频批量导入: {len(paths)} 个")

    def _select_sub_batch(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "批量选择副音频", "", "音频文件 (*.mp3 *.wav *.flac *.m4a *.aac)")
        if not paths:
            return
        self.batch_sub_files = self._sort_by_prefix(paths)
        self.batch_sub_label.setText(f"已选择 {len(paths)} 个副音频")
        self.batch_sub_label.setStyleSheet("color: black;")
        self._log(f"副音频批量导入: {len(paths)} 个")

    def _select_output_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择输出目录", str(Path.home()))
        if path:
            self.output_dir_label.setText(path)
            self.output_dir_label.setStyleSheet("color: black;")

    def _select_subtitle(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择字幕", "", "字幕文件 (*.vtt *.srt *.ass *.lrc)")
        if not path:
            return
        self.sub_input_label.setText(path)
        self.sub_input_label.setStyleSheet("color: black;")
        self.batch_subtitle_files = []
        self.sub_batch_label.setText("未选择")
        self.sub_batch_label.setStyleSheet("color: gray;")
        self._log(f"字幕已选择: {path}")

    def _select_subtitle_batch(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "批量选择字幕", "", "字幕文件 (*.vtt *.srt *.ass *.lrc)")
        if not paths:
            return
        self.batch_subtitle_files = self._sort_by_prefix(paths)
        self.sub_batch_label.setText(f"已选择 {len(paths)} 个字幕文件")
        self.sub_batch_label.setStyleSheet("color: black;")
        self.sub_input_label.setText("未选择")
        self.sub_input_label.setStyleSheet("color: gray;")
        self._log(f"字幕批量导入: {len(paths)} 个")

    def _select_cover(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择封面图片", "", "图片文件 (*.png *.jpg *.jpeg)")
        if not path:
            return
        self.cover_path = path
        self._update_cover_preview(path)
        self._log(f"封面已选择: {path}")

    def _update_cover_preview(self, path: str) -> None:
        pixmap = QPixmap(path)
        if pixmap.isNull():
            self.cover_preview.setText("无法预览")
            return
        scaled = pixmap.scaled(
            self.cover_preview.size(),
            Qt.KeepAspectRatio,
            Qt.SmoothTransformation,
        )
        self.cover_preview.setText("")
        self.cover_preview.setPixmap(scaled)

    def handle_preview(self) -> None:
        if self.preview_thread and self.preview_thread.isRunning():
            self._toast("预览中", "预览生成中，请稍后")
            return
        self.stop_preview()
        self.preview_button.setEnabled(False)
        self.status.showMessage("正在生成预览...")
        worker = PreviewWorker(
            self.main_audio_path,
            self.sub_audio_path,
            self.main_volume_slider.value() / 100,
            self.sub_volume_slider.value() / 100,
            PAN_MAP[self.main_pan_combo.currentText()],
            PAN_MAP[self.sub_pan_combo.currentText()],
        )
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_preview_finished)
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self.preview_thread = thread
        thread.start()

    def stop_preview(self) -> None:
        if self.player.playbackState() != QMediaPlayer.StoppedState:
            self.player.stop()
            self.status.showMessage("预览已停止")
        self._reset_progress()
        if self.preview_temp and os.path.exists(self.preview_temp):
            try:
                os.remove(self.preview_temp)
            except OSError:
                pass
            self.preview_temp = None

    def handle_export(self) -> None:
        if self.batch_mode_checkbox.isChecked():
            self._handle_batch_export()
            return
        name = self.output_name.text().strip()
        if not name:
            self._toast("导出失败", "请填写文件名")
            return
        out_dir = self.output_dir_label.text().strip()
        if not out_dir:
            self._toast("导出失败", "请选择输出目录")
            return
        fmt = self.output_format.currentText()
        output_path = os.path.join(out_dir, f"{name}.{fmt}")

        if self.export_thread and self.export_thread.isRunning():
            self._toast("导出中", "已有导出任务在进行，请稍后")
            return

        self._ensure_console()
        self._console_log("开始导出任务...")
        self.export_button.setEnabled(False)
        self.status.showMessage("正在导出...")
        worker = ExportWorker(
            self.main_audio_path,
            self.sub_audio_path,
            self.main_volume_slider.value() / 100,
            self.sub_volume_slider.value() / 100,
            PAN_MAP[self.main_pan_combo.currentText()],
            PAN_MAP[self.sub_pan_combo.currentText()],
            output_path,
            fmt,
            cover_path=self.cover_path if fmt == "mp3" else None,
        )
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._log_and_console)
        worker.finished.connect(lambda ok, log, path: self._on_export_finished(ok, log, path, out_dir, fmt))
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self.export_thread = thread
        thread.start()

    def handle_subtitle_convert(self) -> None:
        if self.batch_subtitle_files:
            self._handle_batch_subtitle_convert()
            return
        src = self.sub_input_label.text()
        if not src or src == "未选择":
            self._toast("转换失败", "请选择字幕文件")
            return
        target = self.sub_target_combo.currentText()
        ok, msg, out_path = convert_subtitle(src, target)
        self._log(msg)
        if ok and out_path:
            self.sub_output_label.setText(out_path)
            self.sub_output_label.setStyleSheet("color: black;")
            self._toast("转换完成", out_path)
        else:
            self._toast("转换失败", msg)

    def _handle_batch_subtitle_convert(self) -> None:
        target = self.sub_target_combo.currentText()
        progress = QProgressDialog("正在批量转换字幕...", "取消", 0, len(self.batch_subtitle_files), self)
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)
        success = 0
        for idx, path in enumerate(self.batch_subtitle_files, start=1):
            if progress.wasCanceled():
                break
            ok, msg, out_path = convert_subtitle(path, target)
            self._log(msg)
            if ok and out_path:
                success += 1
            progress.setValue(idx)
            QApplication.processEvents()
        progress.close()
        self._toast("批量转换完成", f"成功 {success}/{len(self.batch_subtitle_files)} 个")

    def _handle_batch_export(self) -> None:
        if not self.batch_main_files or not self.batch_sub_files:
            self._toast("批量导出失败", "请先批量选择主/副音频")
            return
        out_dir = self.output_dir_label.text().strip()
        if not out_dir:
            self._toast("批量导出失败", "请选择输出目录")
            return
        fmt = self.output_format.currentText()
        pairs = self._confirm_pairs()
        if not pairs:
            return
        if self.batch_thread and self.batch_thread.isRunning():
            self._toast("批量导出中", "已有批量任务在进行，请稍后")
            return

        name_suffix = self.output_name.text().strip() or "mix"
        parallel = int(self.batch_parallel_combo.currentText())
        self._ensure_console()
        self._console_log("批量导出开始...")
        self.export_button.setEnabled(False)
        self.status.showMessage("正在批量导出...")
        worker = BatchWorker(
            pairs,
            out_dir,
            name_suffix,
            fmt,
            self.main_volume_slider.value() / 100,
            self.sub_volume_slider.value() / 100,
            PAN_MAP[self.main_pan_combo.currentText()],
            PAN_MAP[self.sub_pan_combo.currentText()],
            self.cover_path if fmt == "mp3" else None,
            parallel,
        )
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._log_and_console)
        worker.finished.connect(lambda success, total: self._on_batch_finished(success, total, out_dir, fmt))
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self.batch_thread = thread
        thread.start()

    def _toast(self, title: str, text: str) -> None:
        QMessageBox.information(self, title, text)
        self.status.showMessage(text, 4000)

    def _log(self, text: str) -> None:
        if not text:
            return
        self.log_view.appendPlainText(text.strip())

    def _log_and_console(self, text: str) -> None:
        self._console_log(text)

    def _console_log(self, text: str) -> None:
        if not text:
            return
        if self.console_log_path:
            try:
                with open(self.console_log_path, "a", encoding="utf-8") as handle:
                    handle.write(text.strip() + "\n")
            except OSError:
                pass
        try:
            print(text, flush=True)
        except OSError:
            pass

    def _ensure_console(self) -> None:
        if sys.platform.startswith("win"):
            try:
                import ctypes

                if ctypes.windll.kernel32.GetConsoleWindow() == 0:
                    if not self.console_log_path:
                        log_dir = Path(tempfile.gettempdir()) / "asmr_mix_tools"
                        log_dir.mkdir(parents=True, exist_ok=True)
                        self.console_log_path = str(log_dir / "batch_progress.log")
                        try:
                            with open(self.console_log_path, "w", encoding="utf-8") as handle:
                                handle.write("ASMR 批量/导出日志\n")
                        except OSError:
                            self.console_log_path = None
                    if self.console_log_path and not self.console_process:
                        try:
                            cmd = [
                                "powershell",
                                "-NoExit",
                                "-Command",
                                f"$host.UI.RawUI.WindowTitle='ASMR 处理进度';"
                                f"Get-Content -Path '{self.console_log_path}' -Wait",
                            ]
                            self.console_process = subprocess.Popen(
                                cmd,
                                creationflags=subprocess.CREATE_NEW_CONSOLE,
                            )
                            return
                        except OSError:
                            self.console_process = None
                    ctypes.windll.kernel32.AllocConsole()
                    sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)
                    sys.stderr = open("CONOUT$", "w", encoding="utf-8", buffering=1)
            except Exception:
                return

    def _on_export_finished(self, ok: bool, log: str, output_path: str, out_dir: str, fmt: str) -> None:
        self.export_button.setEnabled(True)
        self._log(log)
        if ok:
            self._copy_cover_if_needed(out_dir, fmt)
            self._toast("导出完成", f"已输出到: {output_path}")
        else:
            self._toast("导出失败", log)

    def _on_batch_finished(self, success: int, total: int, out_dir: str, fmt: str) -> None:
        self.export_button.setEnabled(True)
        self._copy_cover_if_needed(out_dir, fmt)
        self._console_log(f"批量导出完成：成功 {success}/{total}")
        self._toast("批量导出完成", f"成功 {success}/{total} 个")

    def _on_preview_finished(self, ok: bool, tmp_path: str, log: str) -> None:
        self.preview_button.setEnabled(True)
        self._log(log)
        if not ok or not tmp_path:
            self._toast("预览失败", log)
            return
        self.preview_temp = tmp_path
        self._reset_progress()
        self.player.setSource(QUrl.fromLocalFile(tmp_path))
        self.player.play()
        self.status.showMessage("正在播放预览")

    def _format_time(self, ms: int) -> str:
        if ms <= 0:
            return "00:00"
        total_seconds = ms // 1000
        minutes, seconds = divmod(total_seconds, 60)
        return f"{minutes:02d}:{seconds:02d}"

    def _update_time_label(self, pos: int, duration: int) -> None:
        self.time_label.setText(f"{self._format_time(pos)} / {self._format_time(duration)}")

    def _on_duration_changed(self, duration: int) -> None:
        self._duration_ms = max(duration, 0)
        self.position_slider.setRange(0, self._duration_ms)
        self._update_time_label(self.player.position(), self._duration_ms)

    def _on_position_changed(self, pos: int) -> None:
        if not self._slider_user_dragging:
            self.position_slider.setValue(pos)
        self._update_time_label(pos, self._duration_ms)

    def _on_slider_pressed(self) -> None:
        self._slider_user_dragging = True

    def _on_slider_released(self) -> None:
        self._slider_user_dragging = False
        new_pos = self.position_slider.value()
        self.player.setPosition(new_pos)
        self._update_time_label(new_pos, self._duration_ms)

    def _on_slider_moved(self, pos: int) -> None:
        # 仅更新文字，等待释放后再真正跳转
        self._update_time_label(pos, self._duration_ms)

    def _reset_progress(self) -> None:
        self._duration_ms = 0
        self.position_slider.setRange(0, 0)
        self.position_slider.setValue(0)
        self._update_time_label(0, 0)

    def _sort_by_prefix(self, paths: list[str]) -> list[str]:
        def sort_key(path: str) -> tuple:
            name = Path(path).stem
            match = re.match(r"^\d+(?:[._-]\d+)*", name)
            if match:
                parts = [int(p) for p in re.split(r"[._-]", match.group(0))]
                return (0, parts, name.lower())
            return (1, [name.lower()], name.lower())

        return sorted(paths, key=sort_key)

    def _confirm_pairs(self) -> list[tuple[str, str]]:
        main_sorted = self._sort_by_prefix(self.batch_main_files)
        sub_sorted = self._sort_by_prefix(self.batch_sub_files)
        count = min(len(main_sorted), len(sub_sorted))
        if len(main_sorted) != len(sub_sorted):
            QMessageBox.warning(
                self,
                "数量不一致",
                f"主音频 {len(main_sorted)} 个，副音频 {len(sub_sorted)} 个，将仅合成前 {count} 个。",
            )
        if self.settings.value("skip_pairing_confirm", False, type=bool):
            return list(zip(main_sorted[:count], sub_sorted[:count]))
        dialog = PairingDialog(main_sorted[:count], sub_sorted[:count], self)
        if dialog.exec() != QDialog.Accepted:
            return []
        self.settings.setValue("skip_pairing_confirm", dialog.skip_next)
        pairs = list(zip(dialog.main_paths, dialog.sub_paths))
        return pairs

    def _copy_cover_if_needed(self, out_dir: str, fmt: str) -> None:
        if not self.cover_path or fmt != "mp3":
            return
        try:
            target = os.path.join(out_dir, os.path.basename(self.cover_path))
            if not os.path.exists(target):
                shutil.copy2(self.cover_path, target)
        except OSError:
            pass


class PairingDialog(QDialog):
    def __init__(self, main_paths: list[str], sub_paths: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("确认主/副音频对应关系")
        self.main_paths = list(main_paths)
        self.sub_paths = list(sub_paths)
        self.skip_next = False

        layout = QVBoxLayout(self)
        info = QLabel("可拖动副音频列表调整对应关系。")
        layout.addWidget(info)

        lists_layout = QHBoxLayout()
        self.main_list = QListWidget()
        self.main_list.setDragDropMode(QListWidget.NoDragDrop)
        self.sub_list = QListWidget()
        self.sub_list.setDragDropMode(QListWidget.InternalMove)

        for path in self.main_paths:
            item = QListWidgetItem(Path(path).name, self.main_list)
            item.setData(Qt.UserRole, path)
        for path in self.sub_paths:
            item = QListWidgetItem(Path(path).name, self.sub_list)
            item.setData(Qt.UserRole, path)

        lists_layout.addWidget(self._wrap_list("主音频", self.main_list))
        lists_layout.addWidget(self._wrap_list("副音频（可拖动）", self.sub_list))
        layout.addLayout(lists_layout)

        self.skip_checkbox = QCheckBox("本次使用不再提示")
        layout.addWidget(self.skip_checkbox)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _wrap_list(self, title: str, list_widget: QListWidget) -> QWidget:
        box = QGroupBox(title)
        vbox = QVBoxLayout(box)
        vbox.addWidget(list_widget)
        return box

    def accept(self) -> None:
        self.skip_next = self.skip_checkbox.isChecked()
        self.sub_paths = []
        for i in range(self.sub_list.count()):
            item = self.sub_list.item(i)
            path = item.data(Qt.UserRole)
            if path:
                self.sub_paths.append(path)
        super().accept()


def main() -> None:
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
