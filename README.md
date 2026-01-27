## ASMR 混音与字幕转换工具

### 功能
- 主/副音频分别加载，音量 0-200%，声道偏向（左/中/右）
- 试听混音（调用 ffmpeg 生成临时文件播放）
- 导出 mp3/wav，自定义文件名与输出目录
- 批量混音：主/副音频批量导入、拖动调整对应关系
- 批量字幕格式转换：vtt / lrc / srt / ass
- MP3 封面：可选择图片嵌入并复制到输出目录

### 环境准备（使用国内源）
1) 安装 Python 3.10+。  
2) 安装依赖（使用阿里源）：
   ```
   pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/
   ```
3) 安装 ffmpeg 并加入 PATH（若已安装可跳过）：
   - 下载 Windows 版 zip（如 gyan.dev 或 BtbN），解压后将 `bin` 目录加入环境变量 PATH。
   - 或将 `ffmpeg.exe` 与本项目放一起，也可被找到。

### 运行
```
python main.py
```

### 打包为单文件 exe（可选）
```
python -m PyInstaller --clean -F -w main.py -n asmr_mixer --hidden-import=pysubs2
```
生成的 exe 位于 `dist/asmr_mixer.exe`，依赖已打包。

### 使用提示
- 试听前需至少选择主或副音频；导出同理。  
- 输出音量可能溢出，可手动降低主/副音量。  
- 批量混音默认按文件名前缀数字匹配主/副音频，可在确认窗口中拖动调整顺序。  
- 批量导出/转换会弹出任务控制台窗口，显示当前任务与整体进度。  
- 批量并行数可通过环境变量 `ASMR_MIX_WORKERS` 调整（默认最多 2 个并行任务）。  
- 字幕转换：若输入 lrc，会自动推算结束时间（默认下一行开始或 +2s）。  
- 日志面板展示 ffmpeg/pysubs2 反馈，失败时优先查看这里。
