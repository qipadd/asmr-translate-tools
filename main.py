import os
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QAction
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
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


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("ASMR 混音与字幕转换")
        self.resize(960, 640)

        self.main_audio_path: str | None = None
        self.sub_audio_path: str | None = None
        self.preview_temp: str | None = None

        self.player = QMediaPlayer()
        self.audio_out = QAudioOutput()
        self.player.setAudioOutput(self.audio_out)
        self._duration_ms = 0
        self._slider_user_dragging = False

        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(10)

        layout.addWidget(self._build_audio_panel("主音频", is_main=True))
        layout.addWidget(self._build_audio_panel("副音频", is_main=False))
        layout.addLayout(self._build_preview_controls())
        layout.addWidget(self._build_export_panel())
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
        btn_preview = QPushButton("试听混音")
        btn_stop = QPushButton("停止")
        btn_preview.clicked.connect(self.handle_preview)
        btn_stop.clicked.connect(self.stop_preview)
        layout.addWidget(btn_preview)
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

        btn_export = QPushButton("导出文件")
        btn_export.clicked.connect(self.handle_export)

        grid.addWidget(QLabel("文件名"), 0, 0)
        grid.addWidget(self.output_name, 0, 1)
        grid.addWidget(QLabel("格式"), 0, 2)
        grid.addWidget(self.output_format, 0, 3)
        grid.addWidget(QLabel("输出目录"), 1, 0)
        grid.addWidget(self.output_dir_label, 1, 1, 1, 2)
        grid.addWidget(btn_dir, 1, 3)
        grid.addWidget(btn_export, 2, 0, 1, 4)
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

        self.sub_output_label = QLabel("")
        self.sub_output_label.setStyleSheet("color: gray;")

        grid.addWidget(QLabel("输入文件"), 0, 0)
        grid.addWidget(self.sub_input_label, 0, 1, 1, 2)
        grid.addWidget(btn_input, 0, 3)
        grid.addWidget(QLabel("目标格式"), 1, 0)
        grid.addWidget(self.sub_target_combo, 1, 1)
        grid.addWidget(btn_convert, 1, 3)
        grid.addWidget(QLabel("输出路径"), 2, 0)
        grid.addWidget(self.sub_output_label, 2, 1, 1, 3)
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
        self._log(f"字幕已选择: {path}")

    def handle_preview(self) -> None:
        self.stop_preview()
        ok, tmp_path, log = mix_to_temp(
            self.main_audio_path,
            self.sub_audio_path,
            self.main_volume_slider.value() / 100,
            self.sub_volume_slider.value() / 100,
            PAN_MAP[self.main_pan_combo.currentText()],
            PAN_MAP[self.sub_pan_combo.currentText()],
        )
        self._log(log)
        if not ok or not tmp_path:
            self._toast("预览失败", log)
            return
        self.preview_temp = tmp_path
        self._reset_progress()
        self.player.setSource(QUrl.fromLocalFile(tmp_path))
        self.player.play()
        self.status.showMessage("正在播放预览")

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

        ok, log = export_mix(
            self.main_audio_path,
            self.sub_audio_path,
            self.main_volume_slider.value() / 100,
            self.sub_volume_slider.value() / 100,
            PAN_MAP[self.main_pan_combo.currentText()],
            PAN_MAP[self.sub_pan_combo.currentText()],
            output_path,
            fmt,
        )
        self._log(log)
        if ok:
            self._toast("导出完成", f"已输出到: {output_path}")
        else:
            self._toast("导出失败", log)

    def handle_subtitle_convert(self) -> None:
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

    def _toast(self, title: str, text: str) -> None:
        QMessageBox.information(self, title, text)
        self.status.showMessage(text, 4000)

    def _log(self, text: str) -> None:
        if not text:
            return
        self.log_view.appendPlainText(text.strip())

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


def main() -> None:
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
