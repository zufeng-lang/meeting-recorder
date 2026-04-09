# 会议助手 - Meeting Recorder

实时会议录音转写客户端，支持：

- 实时语音转写（ASR）
- 说话人识别与声纹管理
- 会议纪要自动生成（摘要、待办、纪要）
- VAD 自动启停录音
- 历史记录管理

## 安装

### 方式一：EXE 直接运行
从 [Releases](https://github.com/zufeng-lang/meeting-recorder/releases) 下载最新 zip，解压后双击 `会议助手.exe`。

### 方式二：Python 源码运行
```bash
pip install -r requirements.txt
python main.py
```

## 配置
编辑 `config.py` 修改服务器地址等参数。

## 自动更新
启动时自动检查 GitHub Releases 最新版本，有更新会弹窗提示。
