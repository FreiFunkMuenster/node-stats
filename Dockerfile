FROM python:3.13-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY node_stats_exporter/ node_stats_exporter/

USER nobody
EXPOSE 9859
ENV NODE_STATS_SOURCE=/data/raw.json
ENTRYPOINT ["python", "-m", "node_stats_exporter"]
