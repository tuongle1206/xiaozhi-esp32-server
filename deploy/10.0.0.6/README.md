# Triển khai xiaozhi-server trên 10.0.0.6

Server tiếng Việt chạy bằng Docker: ASR Groq `whisper-large-v3` (`language: vi`, `prompt` gợi ý "Lily ơi, Ten"), LLM DeepSeek, TTS VieNeu-TTS chạy local trên CPU (giọng "Mỹ Duyên", stream, âm thanh đầu tiên ~0,5s), trợ lý tên Lily, wake word chạy trên ESP32-S3.

## Địa chỉ

- OTA (cấu hình trên thiết bị): `http://10.0.0.6:8003/xiaozhi/ota/`
- WebSocket: `ws://10.0.0.6:8100/xiaozhi/v1/` (port 8000 trên host đã bị Portainer dùng, nên map sang 8100)

## Cấu trúc trên server (`~/xiaozhi-server/`)

```
xiaozhi-server/
├─ docker-compose.yml              # = deploy/10.0.0.6/docker-compose.yml
├─ data/.config.yaml               # = config.example.yaml + API key (quyền 600)
├─ data/lily-base-prompt.txt       # = deploy/10.0.0.6/lily-base-prompt.txt (template hệ thống)
├─ models/SenseVoiceSmall/model.pt # tải từ modelscope, Docker cần file này để mount
├─ image/Dockerfile                # = deploy/10.0.0.6/image/Dockerfile: image gốc + yt-dlp + deno
├─ data/music_cache/               # nhạc online đã tải (tự dọn khi vượt max_cache_mb)
└─ patches/...                     # code chưa có trong image, mount đè vào container (lấy từ main/xiaozhi-server/):
                                   #   core/providers/tts/vieneu_stream.py, core/providers/asr/openai.py,
                                   #   plugins_func/functions/play_online_music.py,
                                   #   core/handle/helloHandle.py, core/utils/opus_encoder_utils.py,
                                   #   core/providers/tts/base.py (bản của image + base-music.patch)
                                   #   vieneu/apps/openai_speech.py (của ~/vieneu-tts + vieneu-phoneme-dict.patch, mount vào vieneu-tts)
~/vieneu-tts/                      # clone của github.com/pnnbao97/VieNeu-TTS, để build image vieneu-tts:cpu
```

VieNeu chạy trong container `vieneu-tts` cùng mạng Docker; xiaozhi gọi `http://vieneu-tts:8000`. Port 8200 chỉ mở cho localhost để debug (`curl http://127.0.0.1:8200/v1/voices` để xem danh sách giọng). GPU GTX 1060 không dùng được: driver 535 (CUDA 12.2) cũ hơn yêu cầu CUDA 12.8 của bản GPU.

## Triển khai lại

```bash
ssh tuongle@10.0.0.6 'mkdir -p ~/xiaozhi-server/data ~/xiaozhi-server/models/SenseVoiceSmall \
  ~/xiaozhi-server/patches/core/providers/tts ~/xiaozhi-server/patches/core/providers/asr \
  ~/xiaozhi-server/patches/plugins_func/functions ~/xiaozhi-server/image'
# VieNeu-TTS: build image CPU và tạo volume cache model (uid 1000 = user app trong image)
ssh tuongle@10.0.0.6 'git clone --depth 1 https://github.com/pnnbao97/VieNeu-TTS.git ~/vieneu-tts \
  && cd ~/vieneu-tts && docker build -t vieneu-tts:cpu -f docker/Dockerfile.cpu . \
  && docker volume create vieneu_hf && docker run --rm -v vieneu_hf:/c busybox chown -R 1000:1000 /c'
scp main/xiaozhi-server/core/providers/tts/vieneu_stream.py tuongle@10.0.0.6:xiaozhi-server/patches/core/providers/tts/
scp main/xiaozhi-server/core/providers/asr/openai.py tuongle@10.0.0.6:xiaozhi-server/patches/core/providers/asr/
scp main/xiaozhi-server/plugins_func/functions/play_online_music.py tuongle@10.0.0.6:xiaozhi-server/patches/plugins_func/functions/
ssh tuongle@10.0.0.6 'mkdir -p ~/xiaozhi-server/patches/core/handle ~/xiaozhi-server/patches/core/utils'
scp main/xiaozhi-server/core/handle/helloHandle.py tuongle@10.0.0.6:xiaozhi-server/patches/core/handle/
scp main/xiaozhi-server/core/utils/opus_encoder_utils.py tuongle@10.0.0.6:xiaozhi-server/patches/core/utils/
# (cần image xiaozhi-esp32-server:ytdlp đã build) base.py của image cũ hơn repo: lấy bản trong image rồi vá, không chép đè bản của repo
ssh tuongle@10.0.0.6 'docker run --rm --entrypoint cat xiaozhi-esp32-server:ytdlp \
  /opt/xiaozhi-esp32-server/core/providers/tts/base.py' > /tmp/base.py
patch /tmp/base.py deploy/10.0.0.6/base-music.patch
scp /tmp/base.py tuongle@10.0.0.6:xiaozhi-server/patches/core/providers/tts/
# API VieNeu nhận phoneme_dict: lấy file của bản đã clone rồi vá
ssh tuongle@10.0.0.6 'mkdir -p ~/xiaozhi-server/patches/vieneu/apps && cp ~/vieneu-tts/apps/openai_speech.py ~/xiaozhi-server/patches/vieneu/apps/'
ssh tuongle@10.0.0.6 'patch ~/xiaozhi-server/patches/vieneu/apps/openai_speech.py' < deploy/10.0.0.6/vieneu-phoneme-dict.patch
scp deploy/10.0.0.6/image/Dockerfile tuongle@10.0.0.6:xiaozhi-server/image/
scp deploy/10.0.0.6/docker-compose.yml tuongle@10.0.0.6:xiaozhi-server/
scp deploy/10.0.0.6/config.example.yaml tuongle@10.0.0.6:xiaozhi-server/data/.config.yaml
scp deploy/10.0.0.6/lily-base-prompt.txt tuongle@10.0.0.6:xiaozhi-server/data/
ssh tuongle@10.0.0.6 'wget -O ~/xiaozhi-server/models/SenseVoiceSmall/model.pt \
  https://modelscope.cn/models/iic/SenseVoiceSmall/resolve/master/model.pt'
# điền ĐIỀN_GROQ_API_KEY và ĐIỀN_DEEPSEEK_API_KEY trong data/.config.yaml, rồi:
ssh tuongle@10.0.0.6 'cd ~/xiaozhi-server && chmod 600 data/.config.yaml && docker compose up -d --build'
```

## Ghi chú

- Không commit `data/.config.yaml` thật vì file đó chứa API key.
- `enable_wakeup_words_response_cache: false` tắt câu chào cố định bằng tiếng Trung trong code, để LLM tự chào bằng tiếng Việt.
- `wakeup_words: []`: không có wake word nào được xử lý riêng, chữ firmware gửi lên khi nghe "Lily" đi thẳng vào LLM như câu bình thường. Không xóa hẳn khóa này, vì khi đó server dùng danh sách mặc định tiếng Trung.
- `prompt_template: data/lily-base-prompt.txt`: template hệ thống riêng, ngắn và bằng tiếng Việt, thay cho `agent-base-prompt.txt` mặc định (giọng văn vẻ, ví dụ tiếng Trung, nhắc `play_music`). Template được cache trong bộ nhớ nên sửa xong phải restart container.
- Không đưa từ lệnh (như "cửa") vào `prompt` của ASR: khi tiếng không rõ, Whisper hay chèn chữ trong prompt vào kết quả. Với "Lily, cửa", tỉ lệ câu có chữ "cửa" tăng từ khoảng 3% lên khoảng 10%, và cửa bị mở nhầm hai lần trong ngày 04/12/2026.
- Tên bé "Ten": có trong `prompt` của ASR để Whisper không ghi thành "Tên". Khi đọc, sea-g2p (bộ chuyển chữ sang âm của VieNeu) đổi "ten" thành "tên", và không có cách viết nào ra đúng "Ten" thanh ngang: "Tenn" bị đọc theo tiếng Anh, chữ t bật hơi nghe thành "Then". Vì vậy `vieneu-phoneme-dict.patch` cho API VieNeu nhận `phoneme_dict`, và `vieneu_stream.py` gửi mục `phoneme_dict` trong cấu hình TTS (`Ten: "t̪ˈɛn"`). Thêm từ đọc sai khác bằng phiên âm theo kiểu sea-g2p; xem phiên âm của một từ đúng vần: `docker exec vieneu-tts python -c 'from vieneu_utils.phonemize_text import phonemize_text as p; print(p("bé len"))'`.
- `openai.py` (ASR) bỏ cả câu khi khớp những câu Whisper hay bịa ra từ tiếng ồn ("Hãy subscribe cho kênh … để không bỏ lỡ những video"). Thêm mẫu bằng `drop_patterns` trong cấu hình ASR. Khi bỏ câu, Lily nói "Mình chưa nghe rõ, bạn nói lại giùm nha" để người dùng không phải chờ trong im lặng (đổi bằng `drop_reply`, để `""` thì im lặng như cũ).
- `vieneu_stream.py` bỏ các ký tự trang trí (`~`, `*`, `#`, ...) trước khi gửi sang VieNeu, vì VieNeu đọc sai chúng.
- `vieneu_stream.py` cắt tiếng thừa cuối câu: VieNeu thỉnh thoảng (khoảng 10% câu ngắn) im 0,4–1 giây rồi phát thêm một tiếng cụt. Gặp khoảng lặng từ 0,4 giây mà trong câu không còn dấu câu nào để ngừng thì coi như hết câu (`_BabbleGate`).

## Nhạc online

Plugin `play_online_music` (thay cho `play_music`, vốn chỉ đọc thư mục `./music`): LLM gọi với từ khóa bài hát, server tìm trên YouTube bằng yt-dlp, tải phần âm thanh m4a về `data/music_cache/` rồi phát như file âm thanh thường. Lily nói "Đợi xíu, mình mở bài …" trong lúc tải. Bài mới mất khoảng 6 giây (bài 4 phút), bài đã có trong cache khoảng 1 giây. Cấu hình ở mục `plugins.play_online_music` trong `.config.yaml`.

- yt-dlp hay hỏng khi YouTube đổi cách chặn. Cập nhật bằng cách build lại image:
  `docker compose build --build-arg YT_DLP_CACHEBUST=$(date +%s) && docker compose up -d`
- Bộ giải JS của yt-dlp 2026.10.21 (EJS 0.8.0) lỗi với player `main` hiện tại của YouTube (`a.addOnDisposeCallback is not a function`). Video thiếu nhi ("made for kids") chỉ phát qua web client nên báo `This video is not available`. Plugin đặt `player_js_variant: tv` để tránh lỗi này; khi yt-dlp sửa thì có thể đặt `""` để về mặc định.
- Từ player `fa0822aa` (16/12/2026), bản `tv` giải ra tham số `n` sai nên mọi lượt tải bị `HTTP Error 403: Forbidden` (tìm kiếm vẫn được). Plugin đặt `player_js_version: 20802@3071538c` để ép yt-dlp dùng player cũ hơn, vẫn tải được. Khi YouTube thôi nhận player cũ, hoặc khi yt-dlp/EJS bản mới giải được player hiện tại, đặt `""`. Mã STS của một player: `curl -s https://www.youtube.com/s/player/<HASH>/tv-player-ias.vflset/tv-player-ias.js | grep -oE 'signatureTimestamp:?[0-9]+'`. Các player yt-dlp đã gặp nằm trong `~/.cache/yt-dlp/youtube-sigfuncs/` của container.
- Từ khóa chung chung ("nhạc nhẹ nhàng") thường chỉ ra tuyển tập 1–2 giờ, vượt `max_duration`. Khi đó plugin tìm lại với bộ lọc thời lượng 4–20 phút của YouTube.
- Nếu sau này không tải được nữa thì cập nhật yt-dlp trước tiên.
- Chỉ dùng cá nhân: tải âm thanh từ YouTube là vùng xám về bản quyền.

## Home Assistant (MCP)

Lily điều khiển nhà qua MCP Server của Home Assistant (`10.0.0.3:8123`, endpoint `/api/mcp`, streamable-http). Cấu hình ở `~/xiaozhi-server/data/.mcp_server_settings.json` trên server (quyền 600, không commit vì chứa long-lived token của HA):

```json
{
  "mcpServers": {
    "HomeAssistant": {
      "url": "http://10.0.0.3:8123/api/mcp",
      "transport": "streamable-http",
      "headers": { "Authorization": "Bearer <HA_LONG_LIVED_TOKEN>" }
    }
  }
}
```

- Tool MCP được nạp khi thiết bị kết nối (Intent `function_call`), không cần thêm vào `functions`.
- Thiết bị/script nào Lily thấy được là do mục "Exposed entities" của Assist trong HA quyết định.
