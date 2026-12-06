FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py index.html ./

ENV PORT=8080
ENV GOOGLE_CLOUD_PROJECT=swasthyavoice-hackathon
ENV GOOGLE_CLOUD_LOCATION=us-central1
ENV GEMINI_LIVE_MODEL=gemini-live-2.5-flash-native-audio

EXPOSE 8080

CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT}"]
