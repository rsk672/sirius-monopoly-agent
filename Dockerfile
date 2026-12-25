FROM python:3.14-slim
WORKDIR /app
COPY requirements*.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-demo.txt
COPY *.py config.toml qr.html video-qr.html ./
COPY vendor/qr-code.js ./vendor/
COPY bots/ ./bots/
COPY frontend/public/ ./frontend/public/
COPY web/ ./web/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 BIND_HOST=0.0.0.0 PORT=8080
USER 10001:10001
EXPOSE 8080
CMD ["python", "public_demo.py"]
