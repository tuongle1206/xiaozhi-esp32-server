"""VieNeu-TTS (https://github.com/pnnbao97/VieNeu-TTS), streaming over its OpenAI-style API.

VieNeu's ``POST /v1/audio/speech`` returns raw s16le mono PCM as a chunked body when
``response_format`` is ``pcm``. This provider encodes each chunk to Opus as soon as it
arrives, so a sentence starts playing after the first chunk (~0.5 s on CPU) instead of
after the whole sentence has been synthesized.
"""

import io
import re
import time
import wave

import numpy as np
import requests

from config.logger import setup_logging
from core.providers.tts.base import TTSProviderBase
from core.providers.tts.dto.dto import SentenceType
from core.utils.tts import MarkdownCleaner

TAG = __name__
logger = setup_logging()

# Sample rates VieNeu can return directly (it resamples server-side from 48 kHz).
SUPPORTED_SAMPLE_RATES = (8000, 16000, 24000, 48000)

# Ký tự trang trí LLM hay thêm vào câu (vd. "hẹn gặp lại bạn~"); VieNeu đọc sai nên bỏ đi.
_DECORATION_PATTERN = re.compile(r"[~～*#^_|`<>\[\]{}♪♫♥❤★☆→←]+")

# Dấu câu nằm giữa câu: chỗ được phép ngừng lâu.
_PAUSE_PATTERN = re.compile(r"[,.;:!?…，。；：！？–—-]+(?=\s+\w)|\n+")


class _BabbleGate:
    """Cut the stray sound VieNeu sometimes adds after a sentence.

    When the model misses its end token it goes quiet, then utters a fragment that the
    frame cap chops off. Silence is held back until speech resumes, so nothing is delayed;
    a long gap that no punctuation accounts for is taken as the end of the sentence.
    """

    FRAME_S = 0.02
    SPEECH_RMS = 620  # starts the sentence
    QUIET_RMS = 300  # below this a frame counts as silence
    PAUSE_S = 0.2  # a gap this long uses up one punctuation mark
    END_S = 0.4  # a gap this long with no punctuation left ends the sentence
    TAIL_S = 0.2  # silence kept after the last word

    def __init__(self, text, sample_rate):
        self._frame = int(sample_rate * self.FRAME_S) * 2
        self._pauses_left = len(_PAUSE_PATTERN.findall(text))
        self._speaking = False
        self._pending = b""
        self._quiet = []
        self.ended = False

    def feed(self, data):
        """Return the PCM that may be played now; sets ``ended`` once the rest is babble."""
        out = []
        data = self._pending + data
        pos = 0
        while not self.ended and len(data) - pos >= self._frame:
            frame = data[pos : pos + self._frame]
            pos += self._frame
            samples = np.frombuffer(frame, dtype="<i2").astype(np.float32)
            rms = float(np.sqrt(np.mean(samples**2)))
            if not self._speaking:
                self._speaking = rms >= self.SPEECH_RMS
                out.append(frame)
            elif rms < self.QUIET_RMS:
                self._quiet.append(frame)
                if self._pauses_left <= 0 and len(self._quiet) * self.FRAME_S >= self.END_S:
                    self.ended = True
            else:
                if len(self._quiet) * self.FRAME_S >= self.PAUSE_S:
                    self._pauses_left -= 1
                out.extend(self._quiet)
                out.append(frame)
                self._quiet = []
        self._pending = data[pos:]
        return b"".join(out)

    def flush(self):
        """Return what is left to play at the end: a short tail of silence."""
        tail = self._quiet[: round(self.TAIL_S / self.FRAME_S)]
        if not self.ended and len(tail) == len(self._quiet):
            tail = tail + [self._pending[: len(self._pending) // 2 * 2]]
        return b"".join(tail)


class TTSProvider(TTSProviderBase):
    def __init__(self, config, delete_audio_file):
        super().__init__(config, delete_audio_file)
        self.api_url = config.get("api_url", "http://vieneu-tts:8000/v1/audio/speech")
        self.api_key = config.get("api_key") or None
        self.voice = config.get("private_voice") or config.get("voice", "Thùy Dung")
        self.model = config.get("model", "vieneu-v3-turbo")
        self.temperature = float(config.get("temperature", 0.8))
        self.max_retries = int(config.get("max_retries", 2))
        self.connect_timeout = float(config.get("connect_timeout", 5))
        # {"chữ": "phiên âm"}: VieNeu đọc nguyên từ đó (không phân biệt hoa thường) theo phiên âm này
        self.phoneme_dict = {str(k): str(v) for k, v in (config.get("phoneme_dict") or {}).items()}
        # text_to_speak returns WAV bytes, which the base class's to_tts() decodes.
        self.audio_file_type = "wav"

    def _headers(self):
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _sample_rate(self):
        rate = self.conn.sample_rate if self.conn else 24000
        if rate not in SUPPORTED_SAMPLE_RATES:
            raise ValueError(f"VieNeu không hỗ trợ sample rate {rate}, chỉ hỗ trợ {SUPPORTED_SAMPLE_RATES}")
        return rate

    def _prepare_text(self, text):
        text = MarkdownCleaner.clean_markdown(text)
        text = _DECORATION_PATTERN.sub(" ", text)
        if self._correct_words_pattern:
            text = self._correct_words_pattern.sub(lambda m: self.correct_words[m.group(0)], text)
        return text.strip()

    def _post(self, text, sample_rate):
        payload = {
            "model": self.model,
            "input": text,
            "voice": self.voice,
            "response_format": "pcm",
            "sample_rate": sample_rate,
            "temperature": self.temperature,
        }
        if self.phoneme_dict:
            payload["phoneme_dict"] = self.phoneme_dict
        resp = requests.post(
            self.api_url,
            json=payload,
            headers=self._headers(),
            stream=True,
            timeout=(self.connect_timeout, self.tts_timeout),
        )
        if resp.status_code != 200:
            body = resp.text[:200]
            resp.close()
            raise RuntimeError(f"HTTP {resp.status_code}: {body}")
        return resp

    def to_tts_stream(self, text, opus_handler=None) -> None:
        original_text = text
        text = self._prepare_text(text)
        if not text:
            return None
        sentence_id = getattr(self, "current_sentence_id", None)
        sample_rate = self._sample_rate()

        for attempt in range(1, self.max_retries + 2):
            started = False
            gate = _BabbleGate(text, sample_rate)
            t0 = time.perf_counter()
            try:
                with self._post(text, sample_rate) as resp:
                    for chunk in resp.iter_content(chunk_size=4096):
                        if self.conn and self.conn.client_abort:
                            logger.bind(tag=TAG).info(f"Bị ngắt, dừng TTS: {original_text}")
                            return None
                        if not chunk:
                            continue
                        if not started:
                            started = True
                            logger.bind(tag=TAG).debug(
                                f"VieNeu chunk đầu sau {time.perf_counter() - t0:.2f}s: {original_text}"
                            )
                            self.tts_audio_queue.put((SentenceType.FIRST, None, original_text, sentence_id))
                        pcm = gate.feed(chunk)
                        if pcm:
                            self.opus_encoder.encode_pcm_to_opus_stream(
                                pcm, end_of_stream=False, callback=opus_handler
                            )
                        if gate.ended:
                            break  # closing the response also stops VieNeu
                if not started:
                    raise RuntimeError("không nhận được âm thanh")
                # Flush the last partial Opus frame (zero-padded by the encoder).
                self.opus_encoder.encode_pcm_to_opus_stream(gate.flush(), end_of_stream=True, callback=opus_handler)
                logger.bind(tag=TAG).info(
                    f"语音生成成功: {original_text}，耗时{time.perf_counter() - t0:.2f}s，重试{attempt - 1}次"
                )
                return None
            except Exception as e:
                if started:
                    # Part of the sentence has already been sent; a retry would repeat it.
                    self.opus_encoder.encode_pcm_to_opus_stream(b"", end_of_stream=True, callback=opus_handler)
                    logger.bind(tag=TAG).error(f"VieNeu lỗi giữa chừng: {original_text}，错误: {e}")
                    return None
                logger.bind(tag=TAG).warning(f"语音生成失败{attempt}次: {original_text}，错误: {e}")

        logger.bind(tag=TAG).error(f"语音生成失败: {original_text}，请检查VieNeu服务是否正常")
        return None

    async def text_to_speak(self, text, output_file):
        """Whole-sentence synthesis as WAV, used by the base class's non-streaming to_tts()."""
        text = self._prepare_text(text)
        sample_rate = self._sample_rate()
        with self._post(text, sample_rate) as resp:
            pcm = resp.content
        if not pcm:
            raise RuntimeError("không nhận được âm thanh")
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sample_rate)
            w.writeframes(pcm)
        wav_bytes = buf.getvalue()
        if output_file:
            with open(output_file, "wb") as f:
                f.write(wav_bytes)
            return None
        return wav_bytes
