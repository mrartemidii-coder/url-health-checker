FROM mcr.microsoft.com/playwright/python:v1.66.1-noble
USER root
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg tini pulseaudio pulseaudio-utils && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY agent.py web.py ./
USER pwuser
ENV PORT=10000 PYTHONUNBUFFERED=1
EXPOSE 10000
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "web.py"]

