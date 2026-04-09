SERVER_WS_URL = "ws://192.168.0.151:8766"
SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2
CHUNK_MS = 100
CHUNK_FRAMES = int(SAMPLE_RATE * CHUNK_MS / 1000)  # 1600
APP_NAME = "会议助手"
APP_VERSION = "1.1.0"

# 自动更新配置
GITHUB_REPO = "zufeng-lang/meeting-recorder"  # GitHub 仓库 owner/repo
UPDATE_CHECK_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
UPDATE_ENABLED = True

# VAD 自动启停配置
VAD_ENABLED = True
VAD_START_THRESHOLD = 8       # 音量超过此值开始录音 (0-100)
VAD_STOP_THRESHOLD = 3        # 音量低于此值视为静音
VAD_STOP_DELAY_SEC = 30       # 持续静音多少秒后自动停止
VAD_START_CONFIRM_MS = 500    # 持续有声多少毫秒才确认开始（防误触）
