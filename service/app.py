import json
import logging
import os
import random
import sys
import threading
import time
import urllib.request

from flask import Flask, Response, jsonify, request
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.flask import FlaskInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Status, StatusCode
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

PORT = int(os.getenv("PORT", "8080"))

# ---------- Трейсы (OpenTelemetry) ----------
# Адрес берётся из OTEL_EXPORTER_OTLP_ENDPOINT (например http://jaeger:4318),
# имя сервиса - из OTEL_SERVICE_NAME.
resource = Resource.create({"service.name": os.getenv("OTEL_SERVICE_NAME", "demo-service")})
provider = TracerProvider(resource=resource)
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
trace.set_tracer_provider(provider)
tracer = trace.get_tracer("demo-service")


# ---------- Логи (JSON + trace_id) ----------
class JsonFormatter(logging.Formatter):
    def format(self, record):
        ctx = trace.get_current_span().get_span_context()
        data = {
            "time": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "message": record.getMessage(),
            "trace_id": format(ctx.trace_id, "032x") if ctx.is_valid else None,
        }
        return json.dumps(data, ensure_ascii=False)


handler = logging.StreamHandler(sys.stdout)
handler.setFormatter(JsonFormatter())
log = logging.getLogger("demo")
log.setLevel(logging.INFO)
log.addHandler(handler)
log.propagate = False

# ---------- Метрики (RED) ----------
REQUESTS = Counter("http_requests_total", "Всего запросов", ["method", "path", "status"])
ERRORS = Counter("http_errors_total", "Всего ответов 5xx", ["path"])
LATENCY = Histogram(
    "http_request_duration_seconds",
    "Время ответа",
    ["path"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5),
)

app = Flask(__name__)
FlaskInstrumentor().instrument_app(app)  # корневой спан на каждый запрос


@app.before_request
def start_timer():
    request._start = time.perf_counter()


@app.after_request
def record_metrics(resp):
    if request.path != "/metrics":
        elapsed = time.perf_counter() - getattr(request, "_start", time.perf_counter())
        REQUESTS.labels(request.method, request.path, resp.status_code).inc()
        LATENCY.labels(request.path).observe(elapsed)
        if resp.status_code >= 500:
            ERRORS.labels(request.path).inc()
    return resp


PAGE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><title>Demo service</title>
<style>
 body{font-family:sans-serif;max-width:480px;margin:40px auto}
 button{display:block;width:100%;padding:14px;margin:10px 0;font-size:16px;cursor:pointer}
 #out{margin-top:20px;color:#555}
</style></head><body>
<h1>Demo service</h1>
<button onclick="hit('/error')">Создать ошибку</button>
<button onclick="hit('/slow')">Создать задержку</button>
<button onclick="hit('/load')">Нагрузка</button>
<div id="out"></div>
<script>
async function hit(p){
  const o=document.getElementById('out'); o.textContent='...';
  const t=performance.now();
  const r=await fetch(p);
  o.textContent=p+' -> '+r.status+' ('+Math.round(performance.now()-t)+' ms)';
}
</script></body></html>"""


@app.route("/")
def index():
    return Response(PAGE, mimetype="text/html")


@app.route("/ping")
def ping():
    return jsonify(ok=True)


@app.route("/error")
def make_error():
    span = trace.get_current_span()
    err = RuntimeError("искусственная ошибка")
    span.record_exception(err)
    span.set_status(Status(StatusCode.ERROR, str(err)))
    log.error("Создана искусственная ошибка")
    return jsonify(error="internal error"), 500


@app.route("/slow")
def make_slow():
    delay = random.uniform(1, 3)
    log.info(f"Медленный запрос, задержка {delay:.2f} с")
    with tracer.start_as_current_span("slow-dependency"):
        time.sleep(delay)
    return jsonify(delay=round(delay, 2))


def _fire_load(n=200, workers=10):
    def worker():
        for _ in range(n // workers):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{PORT}/ping", timeout=5).read()
            except Exception:
                pass

    threads = [threading.Thread(target=worker) for _ in range(workers)]
    for t in threads:
        t.start()


@app.route("/load")
def load():
    log.info("Запущена нагрузка: 200 запросов")
    threading.Thread(target=_fire_load, daemon=True).start()
    return jsonify(started=True, requests=200)


@app.route("/metrics")
def metrics():
    return Response(generate_latest(), mimetype=CONTENT_TYPE_LATEST)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT)
