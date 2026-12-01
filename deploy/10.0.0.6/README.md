# Triển khai xiaozhi-server trên 10.0.0.6

Server tiếng Việt chạy bằng Docker: ASR Groq `whisper-large-v3-turbo`, LLM DeepSeek, TTS EdgeTTS giọng `vi-VN-NamMinhNeural`, wake word "Jarvis" chạy trên ESP32-S3.

## Địa chỉ

- OTA (cấu hình trên thiết bị): `http://10.0.0.6:8003/xiaozhi/ota/`
- WebSocket: `ws://10.0.0.6:8100/xiaozhi/v1/` (port 8000 trên host đã bị Portainer dùng, nên map sang 8100)

## Cấu trúc trên server (`~/xiaozhi-server/`)

```
xiaozhi-server/
├─ docker-compose.yml              # = deploy/10.0.0.6/docker-compose.yml
├─ data/.config.yaml               # = config.example.yaml + API key (quyền 600)
└─ models/SenseVoiceSmall/model.pt # tải từ modelscope, Docker cần file này để mount
```

## Triển khai lại

```bash
ssh tuongle@10.0.0.6 'mkdir -p ~/xiaozhi-server/data ~/xiaozhi-server/models/SenseVoiceSmall'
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
