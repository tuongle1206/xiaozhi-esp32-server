"""Phát nhạc online: tìm bài trên YouTube bằng yt-dlp, tải phần âm thanh về cache rồi phát.

Cấu hình (tùy chọn) trong .config.yaml:

plugins:
  play_online_music:
    cache_dir: data/music_cache   # nơi lưu bài đã tải; nên nằm trong volume data/
    max_duration: 900             # bỏ qua video dài hơn (giây)
    max_cache_mb: 1000            # vượt quá thì xóa bài nghe lâu nhất
    download_timeout: 25          # phải nhỏ hơn tool_call_timeout (mặc định 30)
    search_results: 10            # số kết quả YouTube xét; chọn bài nhiều view nhất
    player_js_variant: tv         # biến thể player JS cho yt-dlp; "" = mặc định của yt-dlp
    player_js_version: 20802@3071538c  # ép dùng player cũ (STS@HASH); "" = player hiện tại
"""

import os
import re
import math
import time
import asyncio
import threading
import traceback
import unicodedata
import urllib.parse
from typing import TYPE_CHECKING

from core.providers.tts.dto.dto import TTSMessageDTO, SentenceType, ContentType
from plugins_func.register import register_function, ToolType, ActionResponse, Action

if TYPE_CHECKING:
    from core.connection import ConnectionHandler

TAG = __name__

play_online_music_function_desc = {
    "type": "function",
    "function": {
        "name": "play_online_music",
        "description": (
            "Phát một bài hát/bản nhạc tìm trên mạng (YouTube). Gọi khi người dùng muốn "
            "nghe nhạc, mở bài hát, bật nhạc. Nếu người dùng không nói bài cụ thể, "
            "hãy tự chọn một bài hit nổi tiếng hợp ngữ cảnh và ghi rõ tên bài kèm ca sĩ, "
            "không dùng từ khóa chung chung."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "song_name": {
                    "type": "string",
                    "description": (
                        "Từ khóa tìm bài: tên bài, kèm ca sĩ nếu biết. "
                        "Ví dụ: 'Nơi này có anh Sơn Tùng', 'nhạc lofi thư giãn'"
                    ),
                }
            },
            "required": ["song_name"],
        },
    },
}

_DEFAULTS = {
    "cache_dir": "data/music_cache",
    "max_duration": 900,
    "max_cache_mb": 1000,
    "download_timeout": 25,
    "search_results": 10,
    # Bộ giải JS của yt-dlp 2026.10.21 lỗi với player "main" hiện tại của YouTube
    # (a.addOnDisposeCallback is not a function), làm video thiếu nhi (chỉ phát qua
    # web client) báo "This video is not available". Player "tv" giải được.
    "player_js_variant": "tv",
    # Từ player fa0822aa (12/2026), bản "tv" giải ra tham số n sai nên mọi lượt tải
    # bị 403; bản "main" thì bộ giải vẫn lỗi. Ép player 3071538c cũ hơn vẫn tải được.
    # STS lấy từ "signatureTimestamp" trong file tv-player-ias.js của player đó.
    "player_js_version": "20802@3071538c",
}
# bộ lọc tìm kiếm YouTube "4–20 phút", dùng khi kết quả thường toàn là tuyển tập dài
_SP_4_20_MIN = "EgIYAw=="
# bài tốt nhất dưới ~1 triệu view thì tìm thêm với bộ lọc 4–20 phút
_FALLBACK_BELOW_SCORE = 6.0

# từ khóa đã chuẩn hóa -> đường dẫn file, để lần sau không phải tìm lại
_QUERY_INDEX: dict[str, str] = {}
_DOWNLOAD_LOCK = threading.Lock()
_AUDIO_EXTS = (".m4a", ".webm", ".opus", ".mp3", ".ogg")


def _get_config(conn: "ConnectionHandler") -> dict:
    cfg = dict(_DEFAULTS)
    cfg.update(conn.config.get("plugins", {}).get("play_online_music", {}) or {})
    cfg["cache_dir"] = os.path.abspath(cfg["cache_dir"])
    return cfg


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text).lower()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text)).strip()


def _cached_file(cache_dir: str, video_id: str):
    for ext in _AUDIO_EXTS:
        path = os.path.join(cache_dir, video_id + ext)
        if os.path.exists(path):
            return path
    return None


def _prune_cache(cache_dir: str, max_mb: float, keep: str):
    files = [
        os.path.join(cache_dir, f)
        for f in os.listdir(cache_dir)
        if f.endswith(_AUDIO_EXTS)
    ]
    total = sum(os.path.getsize(f) for f in files)
    limit = max_mb * 1024 * 1024
    # xóa bài có thời điểm truy cập (mtime được touch mỗi lần phát) cũ nhất trước
    for f in sorted(files, key=os.path.getmtime):
        if total <= limit:
            break
        if f == keep:
            continue
        total -= os.path.getsize(f)
        os.remove(f)
        for q, p in list(_QUERY_INDEX.items()):
            if p == f:
                del _QUERY_INDEX[q]


# bản phụ (karaoke, remix, live...) thường xếp cao trên YouTube nhưng không phải bản thịnh hành
_SIDE_VERSION_WORDS = (
    "karaoke", "beat", "remix", "cover", "live", "lyric", "lyrics", "sped up",
    "slowed", "8d", "instrumental", "reaction", "hát lại", "tone nữ", "tone nam",
    "shorts", "#short",
)


def _pick_entry(entries, max_duration: int, query: str = ""):
    """Chọn bài nhiều lượt xem nhất trong các kết quả, tránh bản phụ nếu người dùng không hỏi."""
    q = _normalize(query)
    best, best_score = None, None
    for rank, e in enumerate(entries or []):
        if not e or not e.get("id"):
            continue
        if e.get("live_status") in ("is_live", "is_upcoming"):
            continue
        duration = e.get("duration")
        if duration and duration > max_duration:
            continue
        if duration and duration < 60:
            continue  # shorts, đoạn cắt
        title = _normalize(e.get("title") or "")
        views = e.get("view_count") or 0
        score = math.log10(views + 1) - rank * 0.05  # cùng cỡ view thì ưu tiên thứ hạng tìm kiếm
        for w in _SIDE_VERSION_WORDS:
            w = _normalize(w)
            in_title = re.search(rf"(^|\s){re.escape(w)}(\s|$)", title) is not None
            in_query = re.search(rf"(^|\s){re.escape(w)}(\s|$)", q) is not None
            if in_title != in_query:  # bản phụ khi không hỏi, hoặc thiếu kiểu người dùng hỏi
                score -= 3
        if best_score is None or score > best_score:
            best, best_score = e, score
    return best, best_score


def _search_and_download(query: str, cfg: dict, logger) -> tuple[str, str]:
    """Trả về (đường dẫn file, tiêu đề). Chạy đồng bộ trong thread."""
    import yt_dlp

    cache_dir = cfg["cache_dir"]
    os.makedirs(cache_dir, exist_ok=True)
    key = _normalize(query)

    with _DOWNLOAD_LOCK:
        path = _QUERY_INDEX.get(key)
        if path and os.path.exists(path):
            os.utime(path)
            return path, query

        max_duration = int(cfg["max_duration"])
        search_results = int(cfg["search_results"])
        base_opts = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "noprogress": True,
        }
        youtube_args = {
            arg: [str(cfg[arg])]
            for arg in ("player_js_variant", "player_js_version")
            if cfg.get(arg)
        }
        if youtube_args:
            base_opts["extractor_args"] = {"youtube": youtube_args}
        flat_opts = {**base_opts, "extract_flat": "in_playlist"}
        with yt_dlp.YoutubeDL(flat_opts) as ydl:
            result = ydl.extract_info(f"ytsearch{search_results}:{query}", download=False)
        entry, score = _pick_entry(result.get("entries"), max_duration, query)
        if entry is None or score < _FALLBACK_BELOW_SCORE:
            # Từ khóa chung chung ("nhạc thiếu nhi") thường chỉ ra tuyển tập 1-2 giờ:
            # tìm thêm với bộ lọc thời lượng 4–20 phút của YouTube, lấy bài tốt hơn
            url = "https://www.youtube.com/results?" + urllib.parse.urlencode(
                {"search_query": query, "sp": _SP_4_20_MIN}
            )
            with yt_dlp.YoutubeDL({**flat_opts, "playlistend": search_results}) as ydl:
                result = ydl.extract_info(url, download=False)
            entry2, score2 = _pick_entry(result.get("entries"), max_duration, query)
            if entry2 is not None and (entry is None or score2 > score):
                entry = entry2
        if entry is None:
            raise LookupError(f"không có kết quả phù hợp cho '{query}'")

        video_id, title = entry["id"], entry.get("title") or query
        path = _cached_file(cache_dir, video_id)
        if path is None:
            opts = {
                **base_opts,
                # m4a/AAC giải mã nhanh và nhỏ; không có thì lấy audio tốt nhất bất kỳ
                "format": "bestaudio[ext=m4a]/bestaudio",
                "outtmpl": os.path.join(cache_dir, "%(id)s.%(ext)s"),
                "match_filter": yt_dlp.utils.match_filter_func(
                    f"duration <= {max_duration} & !is_live"
                ),
            }
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([f"https://www.youtube.com/watch?v={video_id}"])
            path = _cached_file(cache_dir, video_id)
            if path is None:
                raise RuntimeError(f"tải xong nhưng không thấy file của {video_id}")
            logger.info(f"Đã tải nhạc: {title} ({video_id}) -> {path}")
        else:
            os.utime(path)

        _QUERY_INDEX[key] = path
        try:
            _prune_cache(cache_dir, float(cfg["max_cache_mb"]), keep=path)
        except Exception as e:
            logger.warning(f"Dọn cache nhạc lỗi: {e}")
        return path, title


def _queue(conn: "ConnectionHandler", sentence_id, sentence_type, content_type, **kw):
    conn.tts.tts_text_queue.put(
        TTSMessageDTO(
            sentence_id=sentence_id,
            sentence_type=sentence_type,
            content_type=content_type,
            **kw,
        )
    )


def _say(conn: "ConnectionHandler", sentence_id, text: str):
    conn.tts.store_tts_text(sentence_id, text)
    _queue(
        conn,
        sentence_id,
        SentenceType.MIDDLE,
        ContentType.TEXT,
        content_detail=text,
    )


@register_function(
    "play_online_music", play_online_music_function_desc, ToolType.SYSTEM_CTL
)
async def play_online_music(conn: "ConnectionHandler", song_name: str = ""):
    logger = conn.logger.bind(tag=TAG)
    song_name = (song_name or "").strip()
    if not song_name or song_name.lower() == "random":
        song_name = "nhạc Việt hay nhất"

    cfg = _get_config(conn)
    sentence_id = conn.sentence_id
    intent_llm = conn.intent_type == "intent_llm"
    if intent_llm:
        _queue(conn, sentence_id, SentenceType.FIRST, ContentType.ACTION)

    # Nói ngay trong lúc tải để người dùng không phải chờ trong im lặng
    _say(conn, sentence_id, f"Đợi xíu, mình mở bài {song_name} nha.")

    started = time.time()
    try:
        path, title = await asyncio.wait_for(
            asyncio.to_thread(_search_and_download, song_name, cfg, logger),
            timeout=float(cfg["download_timeout"]),
        )
    except asyncio.TimeoutError:
        logger.error(f"Tải nhạc quá thời gian: {song_name}")
        _say(conn, sentence_id, "Mạng chậm quá, mình tải bài này chưa kịp, bạn thử lại sau nha.")
        if intent_llm:
            _queue(conn, sentence_id, SentenceType.LAST, ContentType.ACTION)
        return ActionResponse(action=Action.RECORD, result="tải nhạc quá thời gian")
    except Exception as e:
        logger.error(f"Phát nhạc online lỗi: {e}\n{traceback.format_exc()}")
        _say(conn, sentence_id, "Xin lỗi, mình không tìm được bài này.")
        if intent_llm:
            _queue(conn, sentence_id, SentenceType.LAST, ContentType.ACTION)
        return ActionResponse(action=Action.RECORD, result=f"lỗi: {e}")

    logger.info(f"Phát nhạc online: {title} ({time.time() - started:.1f}s)")
    if conn.client_abort or conn.sentence_id != sentence_id:
        # người dùng đã ngắt lời hoặc bắt đầu câu mới trong lúc tải
        return ActionResponse(action=Action.RECORD, result="người dùng đã hủy")

    _queue(conn, sentence_id, SentenceType.MIDDLE, ContentType.FILE, content_file=path)
    if intent_llm:
        _queue(conn, sentence_id, SentenceType.LAST, ContentType.ACTION)
    return ActionResponse(
        action=Action.RECORD,
        result=f"Đang phát: {title}",
        response=f"Đang phát {song_name}",
    )
