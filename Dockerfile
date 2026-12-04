FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends tzdata && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 1000 --create-home app && mkdir /data && chown app:app /data
WORKDIR /srv
COPY server/ server/
COPY app/ app/
ENV DATA_DIR=/data PORT=8080 PYTHONUNBUFFERED=1
USER app
VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/status')" || exit 1
CMD ["python", "server/server.py"]
