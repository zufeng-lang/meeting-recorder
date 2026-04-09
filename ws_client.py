"""
WebSocket 客户端模块
- QThread 子类，运行独立事件循环
- 连接 ws://192.168.0.151:8766
- 发送 start 握手、binary PCM 帧、stop 指令
- 接收转写结果，通过 pyqtSignal 发到 UI 线程

信号：
  text_partial(str)    - 实时中间结果
  text_final(str)      - 确认的最终句子
  processing(str)      - 状态提示（如"生成纪要中…"）
  done(dict)           - 录音结束后服务器返回的完整摘要/待办 JSON
  error(str)           - 错误信息
  connected(bool)      - 连接状态变化
"""
from __future__ import annotations

import asyncio
import json
import queue
from typing import Any, Optional

try:
    import websockets
    from websockets.exceptions import ConnectionClosed
except ImportError:
    websockets = None  # type: ignore

from PyQt6.QtCore import QThread, pyqtSignal

from config import SERVER_WS_URL

# Sentinel placed in the send-queue to signal "send stop then disconnect"
_STOP_SENTINEL = object()


class WsClient(QThread):
    text_partial = pyqtSignal(str)
    text_final = pyqtSignal(str)
    processing = pyqtSignal(str)
    done = pyqtSignal(dict)
    error = pyqtSignal(str)
    connected = pyqtSignal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._send_queue: queue.Queue[Any] = queue.Queue()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._running = False
        self._topic: str = ""
        self._ws_url: str = SERVER_WS_URL

    # ------------------------------------------------------------------
    # Public API (called from UI thread)
    # ------------------------------------------------------------------

    def set_url(self, url: str) -> None:
        """Override server URL (from settings page)."""
        self._ws_url = url.strip() or SERVER_WS_URL

    def set_topic(self, topic: str) -> None:
        self._topic = topic

    def send_audio(self, pcm_bytes: bytes) -> None:
        """Enqueue a raw PCM chunk to be sent over WS."""
        if self._running:
            self._send_queue.put(pcm_bytes)

    def request_stop(self) -> None:
        """Tell the server to stop and generate summary."""
        if self._running:
            self._send_queue.put(_STOP_SENTINEL)

    def disconnect_ws(self) -> None:
        """Forcefully tear down the connection and stop the thread."""
        self._running = False
        # Unblock the queue consumer
        self._send_queue.put(None)
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)

    # ------------------------------------------------------------------
    # QThread entry point
    # ------------------------------------------------------------------

    def run(self) -> None:
        if websockets is None:
            self.error.emit("缺少依赖库 websockets，请运行 pip install websockets")
            return

        self._running = True
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._main())
        except Exception as exc:
            self.error.emit(f"WebSocket 运行错误：{exc}")
        finally:
            self._loop.close()
            self._loop = None
            self._running = False
            self.connected.emit(False)

    # ------------------------------------------------------------------
    # Async internals
    # ------------------------------------------------------------------

    async def _main(self) -> None:
        try:
            async with websockets.connect(
                self._ws_url,
                ping_interval=20,
                ping_timeout=10,
                open_timeout=10,
                max_size=10 * 1024 * 1024,
            ) as ws:
                self.connected.emit(True)
                print("[WS] Connected to server", flush=True)
                # Send handshake
                await ws.send(
                    json.dumps(
                        {
                            "type": "start",
                            "meeting_title": self._topic,
                            "sample_rate": 16000,
                            "channels": 1,
                            "sample_width": 2,
                        }
                    )
                )
                # Run sender and receiver concurrently
                await asyncio.gather(
                    self._sender(ws),
                    self._receiver(ws),
                )
        except ConnectionClosed as exc:
            self.error.emit(f"连接已断开：{exc.code} {exc.reason}")
        except OSError as exc:
            print(f"[WS] Connection failed: {exc}", flush=True)
            self.error.emit(f"无法连接服务器 {self._ws_url}：{exc}")
        except Exception as exc:
            self.error.emit(f"WebSocket 错误：{exc}")
        finally:
            self.connected.emit(False)

    async def _sender(self, ws) -> None:
        """Read from send_queue and forward to websocket."""
        loop = asyncio.get_event_loop()
        while self._running:
            # Poll queue without blocking the event loop
            try:
                item = await loop.run_in_executor(
                    None, lambda: self._send_queue.get(timeout=0.1)
                )
            except queue.Empty:
                continue

            if item is None:
                # Forced disconnect signal
                break
            elif item is _STOP_SENTINEL:
                try:
                    await ws.send(json.dumps({"type": "stop"}))
                    self.processing.emit("正在生成会议纪要，请稍候…")
                except Exception:
                    pass
                # Keep reading until server sends done or closes
                break
            else:
                # Binary PCM frame
                try:
                    await ws.send(item)
                except ConnectionClosed:
                    break

    async def _receiver(self, ws) -> None:
        """Read messages from server and emit signals."""
        async for raw in ws:
            if isinstance(raw, bytes):
                # Unexpected binary — ignore
                continue
            try:
                msg: dict = json.loads(raw)
            except json.JSONDecodeError:
                continue

            msg_type = msg.get("type", "")
            print(f"[WS] recv: {raw[:200]}", flush=True)

            if msg_type == "transcript_partial":
                speaker_name = msg.get("speaker_name")
                speaker = msg.get("speaker")
                text = msg.get("text", "")
                if speaker_name:
                    prefix = f"[{speaker_name}] "
                elif speaker is not None:
                    prefix = f"[说话人{speaker + 1}] "
                else:
                    prefix = ""
                print(f"[WS] partial: spk={speaker_name or speaker} {text[:80]}", flush=True)
                self.text_partial.emit(f"{prefix}{text}")
            elif msg_type == "transcript_final":
                speaker_name = msg.get("speaker_name")
                speaker = msg.get("speaker")
                text = msg.get("text", "")
                if speaker_name:
                    prefix = f"[{speaker_name}] "
                elif speaker is not None:
                    prefix = f"[说话人{speaker + 1}] "
                else:
                    prefix = ""
                print(f"[WS] final: spk={speaker_name or speaker} {text[:80]}", flush=True)
                self.text_final.emit(f"{prefix}{text}")
            elif msg_type == "processing":
                self.processing.emit(msg.get("message", "处理中…"))
            elif msg_type == "done":
                self.done.emit(msg)
                break
            elif msg_type == "ack":
                print(f"[WS] ack: {msg}", flush=True)
            elif msg_type == "error":
                print(f"[WS] error: {msg.get('message', '')}", flush=True)
                self.error.emit(msg.get("message", "服务器错误"))
                break
