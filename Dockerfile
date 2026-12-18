FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir flask gunicorn
WORKDIR /app
COPY . .
CMD ["gunicorn","--bind","0.0.0.0:10000","--workers","1","--threads","2","--timeout","600","server:app"]
