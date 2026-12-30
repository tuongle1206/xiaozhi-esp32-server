# Image gốc + yt-dlp (phát nhạc online qua plugin play_online_music) + TinyASR (ASR tiếng Việt chạy local).

# TinyASR chỉ có C API (Rust staticlib): build libtinyasr.a rồi link thành .so để Python gọi bằng ctypes.
# Thư viện tự chọn lệnh SIMD lúc chạy (AVX2/AVX-512...), nên build ở máy nào cũng chạy được trên 10.0.0.6.
FROM rust:1-slim-trixie AS tinyasr
ARG TINYASR_COMMIT=c2e03f26442ab2e4b9e14c3919a85eede2f86d84
ARG TINYASR_MODEL=vi
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
RUN git clone https://github.com/dkaraush/tinyasr.git /src && cd /src && git checkout "$TINYASR_COMMIT" \
    && cargo build --release --features c-api \
    && gcc -shared -o /libtinyasr.so -Wl,--whole-archive target/release/libtinyasr.a -Wl,--no-whole-archive \
       -lm -lpthread -ldl
# Model (~40 MB sau khi giải nén) đóng luôn vào image để khỏi tải lại mỗi lần tạo container
RUN mkdir /models && cd /models \
    && curl -fsSL "https://huggingface.co/TelegramMessenger/TinyASR/resolve/main/models/${TINYASR_MODEL}.tzf.gz" | gunzip > ${TINYASR_MODEL}.tzf \
    && curl -fsSL "https://huggingface.co/TelegramMessenger/TinyASR/resolve/main/models/silero_vad.onnx.gz" | gunzip > silero_vad.onnx

FROM ghcr.nju.edu.cn/xinnan-tech/xiaozhi-esp32-server:server_latest

COPY --from=denoland/deno:bin-2.5.6 /deno /usr/local/bin/deno
COPY --from=tinyasr /libtinyasr.so /opt/tinyasr/libtinyasr.so
COPY --from=tinyasr /models/ /opt/xiaozhi-esp32-server/models/tinyasr/

# YT_DLP_CACHEBUST đổi giá trị để buộc cài lại bản yt-dlp mới nhất
ARG YT_DLP_CACHEBUST=0
RUN pip install --no-cache-dir -U "yt-dlp[default]"
