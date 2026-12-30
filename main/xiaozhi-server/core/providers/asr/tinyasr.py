"""TinyASR 本地语音识别（https://github.com/dkaraush/tinyasr，Apache-2.0）

INT4 Zipformer 模型，CPU 离线运行，每种语言一个约 35 MiB 的模型文件。
库只提供 C API，这里用 ctypes 调用 libtinyasr.so（由 libtinyasr.a 链接而成，见 deploy/10.0.0.6/image/Dockerfile）。
模型只加载一次，所有连接共享（InterfaceType.LOCAL）；每次识别新建一个 tinyasr_file，可在多个线程同时运行。
"""

import asyncio
import contextvars
import ctypes
import gzip
import json
import os
import re
import shutil
import threading
import time
import urllib.request
import uuid
from typing import List, Optional, Tuple

import numpy as np

from config.logger import setup_logging
from core.providers.asr.base import ASRProviderBase
from core.providers.asr.dto.dto import InterfaceType

TAG = __name__
logger = setup_logging()

MODEL_BASE_URL = "https://huggingface.co/TelegramMessenger/TinyASR/resolve/main/models/"
DEFAULT_LIB_PATH = "/opt/tinyasr/libtinyasr.so"
DEFAULT_DROP_REPLY = "Mình chưa nghe rõ, bạn nói lại giùm nha"

# 实例被所有连接共享，所以"本轮是否丢弃"记在当前异步上下文里，而不是实例属性
_drop_state = contextvars.ContextVar("tinyasr_drop_state", default=None)


class TinyASRLib:
    """libtinyasr.so 的最小封装：只用到加载模型和整段识别（tinyasr_file_*）"""

    def __init__(self, lib_path: str):
        lib = ctypes.CDLL(lib_path)
        vp, sz, cp, u32, f32 = (
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_char_p,
            ctypes.c_uint32,
            ctypes.c_float,
        )
        sigs = {
            "tinyasr_version": (u32, []),
            "tinyasr_load_file": (vp, [cp, cp, cp, sz]),
            "tinyasr_free": (None, [vp]),
            "tinyasr_set_threads": (None, [vp, u32]),
            "tinyasr_lang_count": (u32, [vp]),
            "tinyasr_lang": (cp, [vp, u32]),
            "tinyasr_file_new": (vp, [vp, cp, u32, cp, sz]),
            "tinyasr_file_set_context": (None, [vp, cp, cp, cp, f32]),
            "tinyasr_file_push": (None, [vp, ctypes.POINTER(f32), sz]),
            "tinyasr_file_finish": (None, [vp]),
            "tinyasr_file_next": (cp, [vp]),
            "tinyasr_file_free": (None, [vp]),
        }
        for name, (res, args) in sigs.items():
            fn = getattr(lib, name)
            fn.restype = res
            fn.argtypes = args
        self.lib = lib

    @staticmethod
    def _err_buf():
        return ctypes.create_string_buffer(512)

    def load(self, asr_path: str, vad_path: str) -> int:
        err = self._err_buf()
        m = self.lib.tinyasr_load_file(asr_path.encode(), vad_path.encode(), err, len(err))
        if not m:
            raise RuntimeError(f"tinyasr 加载模型失败: {err.value.decode(errors='replace')}")
        return m

    def langs(self, m) -> List[str]:
        return [self.lib.tinyasr_lang(m, i).decode() for i in range(self.lib.tinyasr_lang_count(m))]

    def transcribe(self, m, samples: np.ndarray, lang: str, beam: int, context: Optional[str], score: float) -> str:
        err = self._err_buf()
        f = self.lib.tinyasr_file_new(m, lang.encode(), beam, err, len(err))
        if not f:
            raise RuntimeError(f"tinyasr_file_new 失败: {err.value.decode(errors='replace')}")
        try:
            if context:
                self.lib.tinyasr_file_set_context(f, context.encode(), None, None, score)
            samples = np.ascontiguousarray(samples, dtype=np.float32)
            ptr = samples.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
            texts: List[str] = []

            def drain():
                while True:
                    out = self.lib.tinyasr_file_next(f)
                    if out is None:
                        return
                    for piece in json.loads(out.decode()):
                        t = piece.get("text", "").strip()
                        if t:
                            texts.append(t)

            self.lib.tinyasr_file_push(f, ptr, samples.size)
            drain()
            self.lib.tinyasr_file_finish(f)
            drain()
            return " ".join(texts)
        finally:
            self.lib.tinyasr_file_free(f)


def _ensure_model_file(path: str, url_name: str):
    """模型文件不存在时从 Hugging Face 下载 .gz 并解压"""
    if os.path.isfile(path):
        return
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    url = MODEL_BASE_URL + url_name + ".gz"
    tmp = path + ".part"
    logger.bind(tag=TAG).info(f"正在下载 TinyASR 模型: {url}")
    with urllib.request.urlopen(url, timeout=120) as resp, open(tmp, "wb") as out:
        with gzip.GzipFile(fileobj=resp) as gz:
            shutil.copyfileobj(gz, out)
    os.replace(tmp, path)


class ASRProvider(ASRProviderBase):
    # 进程内共享同一份模型（库和模型只加载一次）
    _shared = {}
    _shared_lock = threading.Lock()

    def __init__(self, config: dict, delete_audio_file: bool):
        super().__init__()
        self.interface_type = InterfaceType.LOCAL
        self.output_dir = config.get("output_dir", "tmp/")
        self.delete_audio_file = delete_audio_file
        self.language = config.get("language", "vi")
        # 模型文件名（不含 .gz），对应 Hugging Face 上 models/ 目录，如 vi.tzf、en-es-it-pt.tzf
        model_name = config.get("model_name", f"{self.language}.tzf")
        model_dir = config.get("model_dir", "models/tinyasr")
        self.model_path = os.path.join(model_dir, model_name)
        self.vad_path = os.path.join(model_dir, "silero_vad.onnx")
        self.lib_path = config.get("lib_path", DEFAULT_LIB_PATH)
        self.beam = int(config.get("beam", 4))
        self.threads = int(config.get("threads", 4))
        # 上下文偏置：专有名词（如人名），提高识别出这些词的概率
        self.context = config.get("context") or None
        self.context_score = float(config.get("context_score", 1.5))
        # 可选：识别后的文本替换 {正则: 替换}（不区分大小写），按顺序执行，如把 "li ly" 统一成 "Lily"
        self.replacements = [
            (re.compile(p, re.IGNORECASE), r) for p, r in (config.get("replace") or {}).items()
        ]
        # 可选：命中正则（不区分大小写）则丢弃整句，并让设备说 drop_reply
        patterns = config.get("drop_patterns") or []
        self.drop_re = (
            re.compile("|".join(f"(?:{p})" for p in patterns), re.IGNORECASE)
            if patterns
            else None
        )
        self.drop_reply = config.get("drop_reply", DEFAULT_DROP_REPLY)

        os.makedirs(self.output_dir, exist_ok=True)

        key = (self.lib_path, self.model_path)
        with ASRProvider._shared_lock:
            if key not in ASRProvider._shared:
                _ensure_model_file(self.model_path, model_name)
                _ensure_model_file(self.vad_path, "silero_vad.onnx")
                lib = TinyASRLib(self.lib_path)
                models = lib.load(self.model_path, self.vad_path)
                if self.threads > 1:
                    lib.lib.tinyasr_set_threads(models, self.threads)
                langs = lib.langs(models)
                logger.bind(tag=TAG).info(
                    f"TinyASR v{lib.lib.tinyasr_version()} 已加载 {self.model_path}，语言: {langs}"
                )
                if not any(l.lower() == self.language.lower() for l in langs):
                    raise ValueError(f"模型 {self.model_path} 不支持语言 {self.language}（支持: {langs}）")
                ASRProvider._shared[key] = (lib, models)
        self.lib, self.models = ASRProvider._shared[key]

    async def handle_voice_stop(self, conn, asr_audio_task: List[bytes]):
        state = {"dropped": False}
        token = _drop_state.set(state)
        try:
            await super().handle_voice_stop(conn, asr_audio_task)
        finally:
            _drop_state.reset(token)
        if state["dropped"] and self.drop_reply and not conn.client_is_speaking:
            self._say(conn, self.drop_reply)

    @staticmethod
    def _say(conn, text: str):
        """不经过 LLM，直接让设备说一句话（完整的 FIRST/LAST 一轮）"""
        from core.providers.tts.dto.dto import ContentType, TTSMessageDTO, SentenceType

        if not conn.tts:
            return
        conn.client_abort = False
        conn.sentence_id = uuid.uuid4().hex
        conn.tts.tts_text_queue.put(TTSMessageDTO(
            sentence_id=conn.sentence_id,
            sentence_type=SentenceType.FIRST,
            content_type=ContentType.ACTION,
        ))
        conn.tts.tts_one_sentence(conn, ContentType.TEXT, content_detail=text)
        conn.tts.tts_text_queue.put(TTSMessageDTO(
            sentence_id=conn.sentence_id,
            sentence_type=SentenceType.LAST,
            content_type=ContentType.ACTION,
        ))

    def _recognize(self, pcm_bytes: bytes) -> str:
        if len(pcm_bytes) % 2:
            pcm_bytes = pcm_bytes[:-1]
        samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        return self.lib.transcribe(
            self.models, samples, self.language, self.beam, self.context, self.context_score
        )

    async def speech_to_text(
        self, opus_data: List[bytes], session_id: str, artifacts=None
    ) -> Tuple[Optional[str], Optional[str]]:
        file_path = artifacts.file_path if artifacts else None
        try:
            if artifacts is None:
                return "", None
            start_time = time.time()
            text = await asyncio.to_thread(self._recognize, artifacts.pcm_bytes)
            for pattern, repl in self.replacements:
                text = pattern.sub(repl, text)
            logger.bind(tag=TAG).debug(
                f"语音识别耗时: {time.time() - start_time:.3f}s | 结果: {text}"
            )
            if text and self.drop_re and self.drop_re.search(text):
                logger.bind(tag=TAG).info(f"丢弃文本: {text}")
                state = _drop_state.get()
                if state is not None:
                    state["dropped"] = True
                return "", file_path
            return text, file_path
        except Exception as e:
            logger.bind(tag=TAG).error(f"语音识别失败: {e}", exc_info=True)
            return "", file_path
