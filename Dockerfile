FROM python:3.12-slim
RUN apt-get update -qq && apt-get install -y -qq ffmpeg avahi-utils libpam0g && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/kirranvr
COPY app.py /opt/kirranvr/app.py
# Agent EXE/MSI hosted from /opt/kirranvr/downloads (admin-placed, not in git)
RUN mkdir -p /opt/kirranvr/downloads
ENV KIRRANVR_HOME=/opt/kirranvr
EXPOSE 8770
CMD ["python3","/opt/kirranvr/app.py","--port","8770"]
