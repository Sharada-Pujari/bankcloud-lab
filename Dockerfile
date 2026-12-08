FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 BANKCLOUD_DB=/app/data/bankcloud.sqlite3
WORKDIR /app
RUN groupadd --system --gid 10001 bankcloud \
    && useradd --system --uid 10001 --gid bankcloud --no-create-home bankcloud \
    && mkdir /app/data && chown bankcloud:bankcloud /app/data
COPY bankcloud/ ./bankcloud/
USER bankcloud
EXPOSE 4178
CMD ["python", "-m", "bankcloud", "--host", "0.0.0.0"]
