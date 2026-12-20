FROM python:3.14-slim
WORKDIR /service
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home invis
COPY app/ app/
COPY migrations/ migrations/
COPY alembic.ini .
EXPOSE 8080
USER invis
CMD ["python", "-m", "app.bot"]
