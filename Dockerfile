FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    DISPLAY=:99 \
    LANG=ko_KR.UTF-8 \
    TZ=Asia/Seoul \
    WINEARCH=win64 \
    WINEPREFIX=/data/wine/win64 \
    KAKAO_SETTINGS_DIR=/data/settings \
    KAKAO_CONTAINER_MANAGED=1 \
    WINEDEBUG=-all \
    WINEDLLOVERRIDES=winegstreamer= \
    PATH=/opt/wine-11.8-staging-amd64/bin:${PATH} \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN dpkg --add-architecture i386 \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
       wine wine32:i386 curl ca-certificates xz-utils cabextract unzip p7zip-full file xvfb xauth openbox fonts-nanum locales tzdata \
       x11vnc novnc websockify xdotool xclip scrot tesseract-ocr tesseract-ocr-kor \
    && sed -i 's/^# *\(ko_KR.UTF-8 UTF-8\)/\1/' /etc/locale.gen \
    && locale-gen \
    && curl --fail --location --silent --show-error \
       https://github.com/Kron4ek/Wine-Builds/releases/download/11.8/wine-11.8-staging-amd64.tar.xz \
       --output /tmp/wine-11.8-staging-amd64.tar.xz \
    && curl --fail --location --silent --show-error \
       https://raw.githubusercontent.com/Winetricks/winetricks/20260125/src/winetricks \
       --output /usr/local/bin/winetricks \
    && chmod 755 /usr/local/bin/winetricks \
    && tar -xJf /tmp/wine-11.8-staging-amd64.tar.xz -C /opt \
    && rm -f /tmp/wine-11.8-staging-amd64.tar.xz \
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
