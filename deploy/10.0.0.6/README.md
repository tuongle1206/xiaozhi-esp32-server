# Triển khai xiaozhi-server trên 10.0.0.6

Server tiếng Việt chạy bằng Docker: ASR Groq `whisper-large-v3-turbo` (`language: vi`), LLM DeepSeek, TTS VieNeu-TTS chạy local trên CPU (giọng "Mỹ Duyên", stream, âm thanh đầu tiên ~0,5s), wake word "Jarvis" chạy trên ESP32-S3.

## Địa chỉ

- OTA (cấu hình trên thiết bị): `http://10.0.0.6:8003/xiaozhi/ota/`
- WebSocket: `ws://10.0.0.6:8100/xiaozhi/v1/` (port 8000 trên host đã bị Portainer dùng, nên map sang 8100)

## Cấu trúc trên server (`~/xiaozhi-server/`)

```
xiaozhi-server/
├─ docker-compose.yml              # = deploy/10.0.0.6/docker-compose.yml
├─ data/.config.yaml               # = config.example.yaml + API key (quyền 600)
├─ models/SenseVoiceSmall/model.pt # tải từ modelscope, Docker cần file này để mount
└─ patches/core/providers/...      # code chưa có trong image, mount đè vào container:
                                   #   tts/vieneu_stream.py, asr/openai.py (lấy từ main/xiaozhi-server/)
~/vieneu-tts/                      # clone của github.com/pnnbao97/VieNeu-TTS, để build image vieneu-tts:cpu
```

VieNeu chạy trong container `vieneu-tts` cùng mạng Docker; xiaozhi gọi `http://vieneu-tts:8000`. Port 8200 chỉ mở cho localhost để debug (`curl http://127.0.0.1:8200/v1/voices` để xem danh sách giọng). GPU GTX 1060 không dùng được: driver 535 (CUDA 12.2) cũ hơn yêu cầu CUDA 12.8 của bản GPU.

## Triển khai lại

```bash
ssh tuongle@10.0.0.6 'mkdir -p ~/xiaozhi-server/data ~/xiaozhi-server/models/SenseVoiceSmall \
  ~/xiaozhi-server/patches/core/providers/tts ~/xiaozhi-server/patches/core/providers/asr'
# VieNeu-TTS: build image CPU và tạo volume cache model (uid 1000 = user app trong image)
ssh tuongle@10.0.0.6 'git clone --depth 1 https://github.com/pnnbao97/VieNeu-TTS.git ~/vieneu-tts \
  && cd ~/vieneu-tts && docker build -t vieneu-tts:cpu -f docker/Dockerfile.cpu . \
  && docker volume create vieneu_hf && docker run --rm -v vieneu_hf:/c busybox chown -R 1000:1000 /c'
scp main/xiaozhi-server/core/providers/tts/vieneu_stream.py tuongle@10.0.0.6:xiaozhi-server/patches/core/providers/tts/
scp main/xiaozhi-server/core/providers/asr/openai.py tuongle@10.0.0.6:xiaozhi-server/patches/core/providers/asr/
scp deploy/10.0.0.6/docker-compose.yml tuongle@10.0.0.6:xiaozhi-server/
scp deploy/10.0.0.6/config.example.yaml tuongle@10.0.0.6:xiaozhi-server/data/.config.yaml
ssh tuongle@10.0.0.6 'wget -O ~/xiaozhi-server/models/SenseVoiceSmall/model.pt \
  https://modelscope.cn/models/iic/SenseVoiceSmall/resolve/master/model.pt'
# điền ĐIỀN_GROQ_API_KEY và ĐIỀN_DEEPSEEK_API_KEY trong data/.config.yaml, rồi:
ssh tuongle@10.0.0.6 'cd ~/xiaozhi-server && chmod 600 data/.config.yaml && docker compose up -d'
```

## Ghi chú

- Không commit `data/.config.yaml` thật vì file đó chứa API key.
- `enable_wakeup_words_response_cache: false` tắt câu chào cố định bằng tiếng Trung trong code, để LLM tự chào bằng tiếng Việt.
- `wakeup_words` phải khớp đúng chữ firmware gửi lên (phân biệt hoa thường). Xem chữ thực tế: `docker logs xiaozhi-esp32-server 2>&1 | grep "大模型收到用户消息"`.
