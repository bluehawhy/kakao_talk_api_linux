FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    DISPLAY=:99 \
    LANG=ko_KR.UTF-8 \
    TZ=Asia/Seoul \
    WINEARCH=win32 \
    WINEPREFIX=/data/wine \
    KAKAO_SETTINGS_DIR=/data/settings \
    KAKAO_CONTAINER_MANAGED=1 \
    WINEDEBUG=-all \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN dpkg --add-architecture i386 \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
       wine wine32:i386 curl ca-certificates xvfb xauth openbox fonts-nanum locales tzdata \
       x11vnc novnc websockify xdotool xclip scrot \
    && sed -i 's/^# *\(ko_KR.UTF-8 UTF-8\)/\1/' /etc/locale.gen \
    && locale-gen \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 app \
    && mkdir -p /data/wine /data/settings /opt/kakao /opt/installer \
    && chown -R app:app /data /opt/kakao /opt/installer

WORKDIR /opt/kakao
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY --chmod=755 docker/entrypoint.sh /usr/local/bin/entrypoint
COPY --chmod=755 docker/debug-desktop.sh /usr/local/bin/debug-desktop
USER app
EXPOSE 8000
ENTRYPOINT ["/usr/local/bin/entrypoint"]
