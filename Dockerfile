FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --system --uid 10001 --no-create-home tokenai
COPY tokenai tokenai
COPY migrations migrations
COPY alembic.ini .
USER 10001
CMD ["python", "-m", "tokenai.bot"]
