import time
import os
import re
from config.logger import setup_logging
from typing import Optional, Tuple, List
from core.providers.asr.dto.dto import InterfaceType
from core.providers.asr.base import ASRProviderBase

import uuid

import requests

TAG = __name__
logger = setup_logging()

# Whisper 在静音/噪音上常凭空生成的 YouTube 片尾语（越南语训练数据所致），命中则丢弃整句
DEFAULT_DROP_PATTERNS = [
    r"subscribe cho kênh",
    r"đăng k[ýí].{0,20}kênh",
    r"không bỏ lỡ những video",
    r"amara\.org",
]

DEFAULT_DROP_REPLY = "Mình chưa nghe rõ, bạn nói lại giùm nha"

class ASRProvider(ASRProviderBase):
    def __init__(self, config: dict, delete_audio_file: bool):
        self.interface_type = InterfaceType.NON_STREAM
        self.api_key = config.get("api_key")
        self.api_url = config.get("base_url")
        self.model = config.get("model_name")
        # 可选：ISO-639-1 语种（如 vi、zh、en），指定后不再自动检测语种，减少误识别
        self.language = config.get("language")
        # 可选：识别提示词，可提供专有名词、领域词汇等上下文
        self.prompt = config.get("prompt")
        self.output_dir = config.get("output_dir")
        # 可选：额外的丢弃正则（不区分大小写），与默认列表合并
        extra = config.get("drop_patterns") or []
        self.drop_re = re.compile(
            "|".join(f"(?:{p})" for p in DEFAULT_DROP_PATTERNS + list(extra)),
            re.IGNORECASE,
        )
        # 丢弃幻觉文本后对用户说的话，避免设备静默；设为空字符串则保持静默
        self.drop_reply = config.get("drop_reply", DEFAULT_DROP_REPLY)
        # 远程 ASR 每个连接一个实例，用实例属性标记本轮是否被丢弃
        self._dropped = False
        self.delete_audio_file = delete_audio_file

        os.makedirs(self.output_dir, exist_ok=True)

    def requires_file(self) -> bool:
        return True

    async def handle_voice_stop(self, conn, asr_audio_task: List[bytes]):
        self._dropped = False
        await super().handle_voice_stop(conn, asr_audio_task)
        if self._dropped and self.drop_reply and not conn.client_is_speaking:
            self._dropped = False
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

    async def speech_to_text(self, opus_data: List[bytes], session_id: str, artifacts=None) -> Tuple[Optional[str], Optional[str]]:
        file_path = None
        try:
            if artifacts is None:
                return "", None
            file_path = artifacts.file_path
                
            logger.bind(tag=TAG).info(f"file path: {file_path}")
            headers = {
                "Authorization": f"Bearer {self.api_key}",
            }
            
            # 使用data参数传递模型名称
            data = {
                "model": self.model
            }
            if self.language:
                data["language"] = self.language
            if self.prompt:
                data["prompt"] = self.prompt


            with open(file_path, "rb") as audio_file:  # 使用with语句确保文件关闭
                files = {
                    "file": audio_file
                }

                start_time = time.time()
                response = requests.post(
                    self.api_url,
                    files=files,
                    data=data,
                    headers=headers
                )
                logger.bind(tag=TAG).debug(
                    f"语音识别耗时: {time.time() - start_time:.3f}s | 结果: {response.text}"
                )

            if response.status_code == 200:
                text = response.json().get("text", "")
                if text and self.drop_re.search(text):
                    logger.bind(tag=TAG).info(f"丢弃疑似幻觉文本: {text}")
                    self._dropped = True
                    return "", file_path
                return text, file_path
            else:
                raise Exception(f"API请求失败: {response.status_code} - {response.text}")
                
        except Exception as e:
            logger.bind(tag=TAG).error(f"语音识别失败: {e}")
            return "", None
        
