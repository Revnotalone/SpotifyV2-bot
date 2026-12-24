FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1

# ffmpeg dipakai untuk remux/kompresi audio; imageio-ffmpeg tetap jadi cadangan.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN mkdir -p data/tmp

CMD ["python", "-u", "main.py"]
