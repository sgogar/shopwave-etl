FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY shopwave ./shopwave
RUN useradd --create-home --uid 10001 appuser
USER appuser
# One image, two uses. The Cloud Run service runs this command; the Cloud Run
# job overrides it with: python -m shopwave.job
CMD ["sh", "-c", "exec gunicorn --bind :${PORT:-8080} --workers 1 --threads 8 --timeout 120 'shopwave.service:create_app()'"]
