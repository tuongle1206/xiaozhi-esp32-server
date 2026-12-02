# Image gốc + yt-dlp (phát nhạc online qua plugin play_online_music).
# yt-dlp cần JS runtime (deno) để giải mã chữ ký YouTube.
FROM ghcr.nju.edu.cn/xinnan-tech/xiaozhi-esp32-server:server_latest

COPY --from=denoland/deno:bin-2.5.6 /deno /usr/local/bin/deno

# YT_DLP_CACHEBUST đổi giá trị để buộc cài lại bản yt-dlp mới nhất
ARG YT_DLP_CACHEBUST=0
RUN pip install --no-cache-dir -U "yt-dlp[default]"
