#!/usr/bin/env python3
"""Synthetic shop service instrumented with the OpenTelemetry Python SDK.

One file serves six roles, selected by SERVICE_ROLE: gateway -> checkout ->
inventory -> payment -> shipping -> notifications. Telemetry follows the demo
contract enforced by the collector, including demo.synthetic=true.
OpenTelemetry is imported only in main() so unit tests need the stdlib only.
"""

import os
import random
import signal
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.1.0"
# role -> (server span name, downstream role)
ROLES = {
    "gateway": ("demo.request", "checkout"),
    "checkout": ("demo.checkout", "inventory"),
    "inventory": ("demo.inventory", "payment"),
    "payment": ("demo.payment", "shipping"),
    "shipping": ("demo.shipping", "notifications"),
    "notifications": ("demo.notifications", None),
}
SCENARIOS = ("browse", "checkout")


def parse_run_id(value):
    """Return a canonical UUID string, or None for absent or malformed input."""
    if not value or len(value) > 36:
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def local_work(role, scenario, rng):
    """Return (seconds of simulated work, whether this hop fails) for one request."""
    if role == "gateway":
        latency = rng.uniform(0.02, 0.08) if scenario == "browse" else rng.uniform(0.005, 0.02)
        failed = scenario == "browse" and rng.random() < 0.02
    elif role == "checkout":
        latency, failed = rng.uniform(0.01, 0.04), rng.random() < 0.01
    elif role == "payment":
        latency, failed = rng.uniform(0.01, 0.03), rng.random() < 0.08
    else:
        latency, failed = rng.uniform(0.01, 0.04), rng.random() < 0.01
    if rng.random() < 0.03:
        latency += rng.uniform(0.2, 0.6)
    return latency, failed


def emit_request_log(logger, severity, attributes, body="Request completed"):
    # The Logs API leaves the event time unset (exported as 1970) unless given.
    logger.emit(timestamp=time.time_ns(), severity_number=severity, severity_text=severity.name,
                body=body, attributes=attributes)


# Fixed synthetic catalog: realistic variety for log exploration, no real data.
# role -> [(severity, event.name, template)]
LOG_CATALOG = {
    "gateway": [
        ("DEBUG", "gateway.route", "Routing {route} to {downstream} (pool {pool_active}/{pool_max} active)"),
        ("INFO", "gateway.cache", "Response cache {cache_result} for {route} key=catalog:{region}:page{page}"),
        ("INFO", "gateway.ratelimit", "Rate limiter allowed request: {tokens} tokens left in bucket {bucket}"),
        ("DEBUG", "gateway.propagation", "Propagated traceparent and baggage to {downstream}"),
        ("INFO", "gateway.feature_flag", "Feature flag {flag} evaluated to {flag_value} for cohort {cohort}"),
    ],
    "checkout": [
        ("INFO", "cart.loaded", "Loaded cart with {items} items, subtotal {currency} {amount}"),
        ("DEBUG", "cart.promotion", "Promotion {promo} evaluated: {promo_result}"),
        ("INFO", "checkout.tax", "Calculated tax {tax_rate}% for region {region}"),
        ("DEBUG", "checkout.session", "Checkout session refreshed, ttl={ttl}s"),
    ],
    "inventory": [
        ("INFO", "inventory.reserve", "Reserved {qty} x {sku} in warehouse {warehouse}"),
        ("DEBUG", "inventory.cache", "Stock cache {cache_result} for {sku} (entry age {age_ms} ms)"),
        ("INFO", "inventory.level", "Stock level for {sku}: {stock} units remaining in {warehouse}"),
    ],
    "payment": [
        ("INFO", "payment.authorize", "Authorization approved by {provider} in {provider_ms} ms"),
        ("DEBUG", "payment.db", "Executed payments.insert_transaction in {db_ms} ms (pool {pool_active}/{pool_max})"),
        ("INFO", "payment.fraud", "Fraud score {fraud_score} below threshold 0.80 (rule set {ruleset})"),
    ],
    "shipping": [
        ("INFO", "shipping.quote", "Quoted {carrier} {service_level}: {currency} {ship_cost}, ETA {eta_days} days"),
        ("DEBUG", "shipping.label", "Generated label for {parcel_kg} kg parcel via {carrier} API"),
        ("INFO", "shipping.zone", "Resolved destination zone {zone} from warehouse {warehouse}"),
    ],
    "notifications": [
        ("INFO", "notify.email", "Queued order confirmation email template {template} (locale {locale})"),
        ("DEBUG", "notify.push", "Push notification skipped: synthetic device not registered"),
        ("INFO", "notify.webhook", "Delivered order.created webhook in {webhook_ms} ms (attempt {attempt})"),
    ],
}
# role -> [(event.name, template)] for slow or degraded requests.
WARNINGS = {
    "gateway": [("gateway.slow_upstream", "Upstream {downstream} slow: {elapsed} ms exceeds 250 ms budget"),
                ("gateway.retry", "Retrying {downstream} after connection reset (attempt {attempt}/3)")],
    "checkout": [("cart.repriced", "Price for {sku} changed during checkout; cart repriced"),
                 ("checkout.session_store", "Session store latency high: {db_ms} ms")],
    "inventory": [("inventory.low_stock", "Low stock for {sku}: {stock_low} units below reorder point 20"),
                  ("inventory.cache_ratio", "Stock cache hit ratio dropped to {hit_ratio}%")],
    "payment": [("payment.provider_slow", "{provider} responded slowly ({provider_ms} ms); consider failover"),
                ("payment.pool", "Database connection pool near capacity ({pool_max}/{pool_max})")],
    "shipping": [("shipping.cached_rates", "{carrier} rate API degraded; using cached rates"),
                 ("shipping.address", "Address validation returned partial match for zone {zone}")],
    "notifications": [("notify.throttled", "Email provider throttled request; backing off {backoff_ms} ms"),
                      ("notify.webhook_retry", "Webhook endpoint returned 429; scheduling retry {attempt}")],
}
# role -> [(error.type, template)] for failures that originate in that service.
ERRORS = {
    "gateway": [("TemplateError", "Rendering {route} failed: catalog template raised TemplateError"),
                ("TimeoutError", "Request to {route} timed out after 5000 ms")],
    "checkout": [("ValidationError", "Cart validation failed: coupon {promo} expired"),
                 ("SerializationError", "Failed to serialize cart {cart_id}: unexpected null price")],
    "inventory": [("OutOfStockError", "Cannot reserve {qty} x {sku}: only {stock_low} available"),
                  ("LockTimeoutError", "Row lock timeout on inventory item {sku} after 2000 ms")],
    "payment": [("CardDeclined", "Payment declined by {provider}: insufficient_funds (synthetic card)"),
                ("DatabaseError", "payments.insert_transaction failed: deadlock detected"),
                ("ProviderTimeout", "{provider} authorization timed out after 3000 ms")],
    "shipping": [("CarrierUnavailable", "{carrier} API unavailable: 503 Service Unavailable"),
                 ("AddressError", "Address validation failed for zone {zone}")],
    "notifications": [("SmtpError", "SMTP relay rejected message: 451 temporary local failure"),
                      ("WebhookError", "order.created webhook failed after 3 attempts")],
}


def synthetic_values(rng, role, scenario, elapsed_ms):
    """Random but plausible template values; none identify real people or systems."""
    sku = f"SKU-{rng.randint(1000, 1099)}"
    pool_max = 20
    return {
        "route": f"/{scenario}", "downstream": ROLES[role][1] or "none", "elapsed": round(elapsed_ms),
        "pool_active": rng.randint(1, pool_max), "pool_max": pool_max,
        "cache_result": rng.choice(("hit", "hit", "hit", "miss", "stale")),
        "region": rng.choice(("us-east", "us-west", "eu-north", "ap-south")), "page": rng.randint(1, 12),
        "tokens": rng.randint(5, 100), "bucket": rng.choice(("anonymous", "partner", "internal")),
        "flag": rng.choice(("new-checkout-ui", "fast-shipping", "recommendations-v2")),
        "flag_value": rng.choice(("on", "off")), "cohort": rng.choice(("A", "B", "control")),
        "items": rng.randint(1, 8), "currency": "USD", "amount": f"{rng.uniform(9, 480):.2f}",
        "promo": rng.choice(("SPRING10", "FREESHIP", "VIP20", "none")),
        "promo_result": rng.choice(("applied", "not eligible", "expired")),
        "tax_rate": rng.choice((0, 5.5, 7.25, 8.875, 20)), "ttl": rng.choice((300, 600, 900)),
        "qty": rng.randint(1, 4), "sku": sku, "warehouse": rng.choice(("WH-PHX", "WH-SEA", "WH-AMS")),
        "age_ms": rng.randint(5, 9000), "stock": rng.randint(20, 900), "stock_low": rng.randint(0, 19),
        "hit_ratio": rng.randint(40, 75),
        "provider": rng.choice(("stripe-sandbox", "adyen-test", "paypal-sandbox")),
        "provider_ms": rng.randint(80, 2500), "db_ms": rng.randint(2, 400),
        "fraud_score": f"{rng.uniform(0.01, 0.6):.2f}", "ruleset": rng.choice(("v12", "v13-canary")),
        "carrier": rng.choice(("UPS", "FedEx", "DHL", "USPS")),
        "service_level": rng.choice(("ground", "2-day", "overnight")),
        "ship_cost": f"{rng.uniform(4, 45):.2f}", "eta_days": rng.randint(1, 7),
        "parcel_kg": f"{rng.uniform(0.2, 12):.1f}", "zone": rng.randint(1, 8),
        "template": rng.choice(("order-confirmation-v3", "order-confirmation-v4")),
        "locale": rng.choice(("en-US", "de-DE", "he-IL", "ja-JP")),
        "webhook_ms": rng.randint(20, 900), "attempt": rng.randint(1, 3),
        "backoff_ms": rng.choice((250, 500, 1000, 2000)), "cart_id": f"cart-{rng.randint(10000, 99999)}",
    }


def plan_request_logs(role, scenario, outcome, cause, elapsed_ms, rng):
    """Return [(severity, body, extra attributes)] describing one handled request."""
    values = synthetic_values(rng, role, scenario, elapsed_ms)
    catalog = LOG_CATALOG[role]
    picks = rng.sample(catalog, k=min(len(catalog), 1 + (rng.random() < 0.4)))
    logs = [(severity, template.format_map(values), {"event.name": event})
            for severity, event, template in picks]
    if elapsed_ms > 200 or rng.random() < 0.05:
        event, template = rng.choice(WARNINGS[role])
        logs.append(("WARN", template.format_map(values), {"event.name": event}))
    status = 200
    if outcome == "error":
        status = 500
        if cause == "downstream":
            error_type = "UpstreamError"
            body = f"Downstream {values['downstream']} returned an error for {values['route']}; failing request"
        else:
            error_type, template = rng.choice(ERRORS[role])
            body = template.format_map(values)
        logs.append(("ERROR", body, {"event.name": f"{role}.failure", "error.type": error_type}))
    summary = f"GET {values['route']} {status} in {values['elapsed']} ms"
    logs.append(("ERROR" if status >= 500 else "INFO", summary, {
        "event.name": "http.server.request", "http.request.method": "GET",
        "http.route": values["route"], "http.response.status_code": status,
    }))
    return logs


BACKGROUND = [
    ("INFO", "health.check", "Health check passed: dependencies reachable, uptime {uptime} min"),
    ("DEBUG", "runtime.gc", "GC generation 2 collected {gc_objects} objects in {gc_ms} ms"),
    ("INFO", "config.reload", "Configuration reloaded from ConfigMap revision {revision}"),
    ("DEBUG", "pool.stats", "Connection pool stats: active={pool_active} idle={pool_idle} waiting=0"),
    ("INFO", "cache.evict", "Evicted {evicted} expired cache entries"),
    ("WARN", "runtime.memory", "Resident memory {rss_mb} MiB is above 80% of the container limit"),
    ("WARN", "telemetry.export", "Telemetry export retried after transient 503 from collector"),
]


def plan_background_log(role, rng):
    """Return (severity, event.name, body) for one periodic maintenance log."""
    level, event, template = rng.choice(BACKGROUND)
    values = {"uptime": rng.randint(5, 4000), "gc_objects": rng.randint(200, 40000),
              "gc_ms": rng.randint(1, 60), "revision": rng.randint(3, 40),
              "pool_active": rng.randint(0, 8), "pool_idle": rng.randint(2, 12),
              "evicted": rng.randint(1, 500), "rss_mb": rng.randint(205, 250)}
    return level, f"{role}.{event}", template.format_map(values)


class IntervalMean:
    """Thread-safe mean per key, reset on every collection."""

    def __init__(self):
        self._lock = threading.Lock()
        self._totals = {}

    def record(self, key, value):
        with self._lock:
            total, count = self._totals.get(key, (0.0, 0))
            self._totals[key] = (total + value, count + 1)

    def collect(self):
        with self._lock:
            totals, self._totals = self._totals, {}
        return {key: total / count for key, (total, count) in totals.items()}


class Shop:
    def __init__(self, role, downstream_url, otel, rng=None):
        from opentelemetry.metrics import Observation

        self.role = role
        self.span_name, downstream = ROLES[role]
        self.downstream_url = downstream_url if downstream else None
        self.otel = otel
        self.rng = rng or random.Random()
        self.tracer = otel["trace"].get_tracer("fabric-rti-monitoring-demo", VERSION)
        meter = otel["metrics"].get_meter("fabric-rti-monitoring-demo", VERSION)
        self.requests = meter.create_counter(
            "demo.requests", unit="{request}", description="Requests handled by this service")
        self.durations = IntervalMean()

        def observe(_options):
            for (scenario, outcome), mean in self.durations.collect().items():
                yield Observation(mean, {"demo.scenario": scenario, "outcome": outcome})

        # A gauge, not a histogram: the Fabric views read demo.request.duration as Gauge.
        meter.create_observable_gauge(
            "demo.request.duration", callbacks=[observe], unit="ms",
            description="Mean request duration per export interval")
        self.log = otel["logs"].get_logger("fabric-rti-monitoring-demo", VERSION)

    def handle(self, scenario, headers):
        """Serve one request inside the caller's trace; return an HTTP status."""
        otel = self.otel
        parent = otel["propagate"].extract(headers)
        run_id = parse_run_id(otel["baggage"].get_baggage("demo.run_id", parent))
        details = {"demo.scenario": scenario}
        if run_id:
            details["demo.run_id"] = run_id
        started = time.perf_counter()
        token = otel["context"].attach(parent)
        try:
            with self.tracer.start_as_current_span(
                    self.span_name, kind=otel["SpanKind"].SERVER, attributes=details) as span:
                failed, cause = self._work(scenario, details)
                outcome = "error" if failed else "success"
                span.set_attribute("outcome", outcome)
                span.set_status(otel["StatusCode"].ERROR if failed else otel["StatusCode"].OK)
                hop_ms = (time.perf_counter() - started) * 1000
                # Emitted inside the span so the records carry its trace and span IDs.
                for level, body, extra in plan_request_logs(
                        self.role, scenario, outcome, cause, hop_ms, self.rng):
                    emit_request_log(self.log, otel["SeverityNumber"][level],
                                     {**details, "outcome": outcome, **extra}, body)
        finally:
            otel["context"].detach(token)
        elapsed_ms = (time.perf_counter() - started) * 1000
        dimensions = {"demo.scenario": scenario, "outcome": outcome}
        self.requests.add(1, dimensions)
        self.durations.record((scenario, outcome), elapsed_ms)
        return 500 if failed else 200

    def _work(self, scenario, details):
        latency, failed = local_work(self.role, scenario, self.rng)
        if self.role == "payment":
            with self.tracer.start_as_current_span(
                    "demo.postgres.query", kind=self.otel["SpanKind"].CLIENT, attributes=details) as query:
                time.sleep(latency)
                query.set_attribute("outcome", "error" if failed else "success")
                if failed:
                    query.set_status(self.otel["StatusCode"].ERROR)
        else:
            time.sleep(latency)
        if failed or not self.downstream_url or scenario != "checkout":
            return failed, "local"
        headers = {}
        self.otel["propagate"].inject(headers)
        request = urllib.request.Request(f"{self.downstream_url}/{scenario}", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status != 200, "downstream"
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            return True, "downstream"

    def background_tick(self):
        """Emit one maintenance log that is not tied to a request."""
        level, event, body = plan_background_log(self.role, self.rng)
        emit_request_log(self.log, self.otel["SeverityNumber"][level], {"event.name": event}, body)


def make_handler(shop):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            if path == "/healthz":
                return self._reply(200)
            scenario = path.strip("/")
            allowed = SCENARIOS if shop.role == "gateway" else ("checkout",)
            if scenario not in allowed:
                return self._reply(404)
            # Propagators look up lower-case keys; urllib sends capitalized names.
            headers = {key.lower(): value for key, value in self.headers.items()}
            return self._reply(shop.handle(scenario, headers))

        def _reply(self, status):
            body = b"ok\n" if status == 200 else b"failed\n"
            self.send_response(status)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return Handler


def setup_telemetry(role):
    from opentelemetry import baggage, context, metrics, propagate, trace
    from opentelemetry._logs import SeverityNumber, set_logger_provider
    from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk._logs import LoggerProvider
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.trace import SpanKind, StatusCode

    # Resource.create also merges OTEL_RESOURCE_ATTRIBUTES (the k8s.* keys).
    # demo.synthetic must be a boolean, so it is set in code, not by env var.
    resource = Resource.create({
        "service.name": role,
        "service.version": VERSION,
        "deployment.environment.name": os.environ.get("DEPLOYMENT_ENVIRONMENT", "aks"),
        "demo.synthetic": True,
    })
    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(tracer_provider)
    meter_provider = MeterProvider(resource=resource, metric_readers=[
        PeriodicExportingMetricReader(OTLPMetricExporter())])
    metrics.set_meter_provider(meter_provider)
    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter()))
    set_logger_provider(logger_provider)
    return {
        "trace": trace, "metrics": metrics, "logs": logger_provider, "propagate": propagate,
        "baggage": baggage, "context": context, "SpanKind": SpanKind, "StatusCode": StatusCode,
        "SeverityNumber": SeverityNumber,
        "providers": (meter_provider, tracer_provider, logger_provider),
    }


def main():
    role = os.environ.get("SERVICE_ROLE", "")
    if role not in ROLES:
        print(f"SERVICE_ROLE must be one of {', '.join(ROLES)}", file=sys.stderr)
        return 2
    downstream_url = os.environ.get("DOWNSTREAM_URL", "").rstrip("/")
    if ROLES[role][1] and not downstream_url.startswith(("http://", "https://")):
        print("DOWNSTREAM_URL must be an HTTP(S) URL for this role", file=sys.stderr)
        return 2
    port = os.environ.get("PORT", "8080")
    if not port.isdigit() or not 1024 <= int(port) <= 65535:
        print("PORT must be an unprivileged TCP port", file=sys.stderr)
        return 2
    otel = setup_telemetry(role)
    shop = Shop(role, downstream_url, otel)
    server = ThreadingHTTPServer(("0.0.0.0", int(port)), make_handler(shop))
    stopping = threading.Event()

    def maintenance():
        while not stopping.wait(shop.rng.uniform(10, 30)):
            shop.background_tick()

    threading.Thread(target=maintenance, daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    print(f"{role} listening on :{port}", flush=True)
    try:
        server.serve_forever()
    finally:
        stopping.set()
        server.server_close()
        for provider in otel["providers"]:
            provider.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
