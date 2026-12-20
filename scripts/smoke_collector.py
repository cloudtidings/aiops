#!/usr/bin/env python3
"""Run the demo and rendered production collector profiles against a debug sink, without Azure access."""

import argparse
import contextlib
import copy
import importlib.util
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
IMAGE = 'otel/opentelemetry-collector-contrib:0.141.0'
# Config path -> extra environment and a marker the debug sink must show.
CONFIGS = {
    'collector/cloud.yaml': ({}, None),
    'k8s/otel-demo/files/collector.yaml': ({'K8S_CLUSTER_NAME': 'smoke-aks-cluster'}, 'smoke-aks-cluster'),
}
# Production platform -> extra environment, marker and log body mode. Both modes run on the pinned collector.
PRODUCTION = {
    'container-apps': ({}, None, 'mask'),
    'aks': ({'K8S_CLUSTER_NAME': 'smoke-aks-cluster'}, 'smoke-aks-cluster', 'remove'),
}
POLICY = {'environment': 'prod', 'services': ['orders-api', 'payments-worker']}


def load(name, path):
    module_spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    return module


emit = load('demo_emit', ROOT / 'demo/emit.py')
profile = load('collector_profile', ROOT / 'scripts/render-collector-profile.py')


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True, stderr=subprocess.STDOUT).strip()


def local_address():
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        return f'127.0.0.1:{listener.getsockname()[1]}'


def debug_config(text, label):
    prefix, _, exporter_and_service = text.partition('\nexporters:\n')
    _, separator, service = exporter_and_service.partition('\nservice:\n')
    if not separator:
        raise RuntimeError(f'{label} structure changed; review smoke configuration')
    # Preserve receivers, processors, and env: config loading. Replace only the
    # remote sink so this test cannot write to a cloud database.
    config = prefix.replace('scrape_interval: 30s', 'scrape_interval: 2s\n          scrape_timeout: 1s')
    config += '\nexporters:\n  debug:\n    verbosity: detailed\n    sending_queue:\n      enabled: true\n'
    config += '  debug/self:\n    verbosity: detailed\n    sending_queue:\n      enabled: true\n\nservice:\n'
    return config + service.replace('azuredataexplorer', 'debug')


@contextlib.contextmanager
def collector(config, extra_env, platform):
    """Start the pinned collector, wait for health and idle self-metrics, then yield its endpoint and log reader."""
    binary = os.environ.get('OTELCOL_BIN')
    if binary:
        version = subprocess.check_output([binary, '--version'], text=True, stderr=subprocess.STDOUT)
        if version.strip().split()[-1] != IMAGE.split(':')[-1]:
            raise RuntimeError(f'Expected {IMAGE}, got {version.strip()}')
        receiver, probe, scrape = local_address(), local_address(), local_address()
        config = config.replace('0.0.0.0:4318', receiver).replace('0.0.0.0:13133', probe)
        config = config.replace('127.0.0.1:8888', scrape).replace('port: 8888', 'port: ' + scrape.split(':')[1])
    environment = {**os.environ, **extra_env, 'OTEL_CONFIG': config}
    env_flags = [flag for key in ['OTEL_CONFIG', *extra_env] for flag in ('--env', key)]
    name = f'fabric-rti-smoke-{os.getpid()}'
    created = False
    process = None
    output = tempfile.TemporaryFile()

    def read_logs():
        if not binary:
            return docker('logs', name)
        output.seek(0)
        return output.read().decode(errors='replace')

    try:
        if binary:
            process = subprocess.Popen([binary, '--config=env:OTEL_CONFIG'], env=environment,
                                       stdout=output, stderr=subprocess.STDOUT)
            endpoint, health = 'http://' + receiver, 'http://' + probe
        else:
            subprocess.run(['docker', 'run', '--detach', '--name', name,
                            '--publish', '127.0.0.1::4318', '--publish', '127.0.0.1::13133',
                            *env_flags, IMAGE, '--config=env:OTEL_CONFIG'],
                           check=True, env=environment, stdout=subprocess.DEVNULL)
            created = True
            endpoint = 'http://' + docker('port', name, '4318/tcp').splitlines()[0]
            health = 'http://' + docker('port', name, '13133/tcp').splitlines()[0]
        created = True
        deadline = time.monotonic() + 40
        while True:
            if process and process.poll() is not None:
                raise RuntimeError('Collector exited during startup')
            try:
                with urllib.request.urlopen(health, timeout=2) as response:
                    if response.status == 200:
                        break
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                pass
            if time.monotonic() > deadline:
                raise RuntimeError('Collector did not become healthy')
            time.sleep(0.5)

        deadline = time.monotonic() + 20
        idle = ['otelcol_process_uptime', 'otelcol_exporter_queue_size', 'otelcol_exporter_queue_capacity',
                'data_type: Str(traces)', 'service.instance.id: Str(', f'aiops.collector: Str({platform})']
        while True:
            logs = read_logs()
            if all(item in logs for item in idle):
                break
            if time.monotonic() > deadline:
                raise RuntimeError(f'Missing idle collector evidence: {[item for item in idle if item not in logs]}')
            time.sleep(0.5)
        yield endpoint, read_logs
    except Exception:
        if created:
            print(read_logs())
        raise
    finally:
        if process:
            process.terminate()
            process.wait(timeout=10)
        output.close()
        if created and not binary:
            docker('rm', '--force', name)


def wait_for(read_logs, expected, forbidden, failure):
    deadline = time.monotonic() + 15
    while True:
        logs = read_logs()
        if all(item in logs for item in expected):
            break
        if time.monotonic() > deadline:
            raise RuntimeError(f'Missing debug evidence: {[item for item in expected if item not in logs]}')
        time.sleep(0.5)
    leaked = [value for value in forbidden if value in logs]
    if leaked:
        raise RuntimeError(f'{failure}: {leaked}')


SELF_AFTER_TRAFFIC = [*(f'otelcol_exporter_send_failed_{suffix}' for suffix in ('spans', 'metric_points', 'log_records')),
                      'otelcol_receiver_refused_spans']
SELF_FORBIDDEN = ['otelcol_spoof', 'exporter: Str(debug/self)', 'otelcol_process_cpu']


def demo_traffic(endpoint, read_logs, marker):
    forbidden = 'REMOVE_ME_FROM_TELEMETRY'
    payloads = emit.make_payloads(4)
    for signal, payload in payloads.items():
        envelope = payload[next(iter(payload))][0]
        envelope['resource']['attributes'].append(emit.attribute('private.payload', forbidden))
        if signal == 'logs' and not marker:
            envelope['scopeLogs'][0]['logRecords'][0]['body'] = {'stringValue': forbidden}
        if signal == 'metrics':
            spoof = copy.deepcopy(envelope['scopeMetrics'][0]['metrics'][0])
            spoof['name'] = 'otelcol_spoof'
            envelope['scopeMetrics'][0]['metrics'].append(spoof)
        emit.send(endpoint, signal, payload)

    dropped = copy.deepcopy(emit.make_payloads(0)['logs'])
    attributes = dropped['resourceLogs'][0]['resource']['attributes']
    for attribute in attributes:
        if attribute['key'] == 'demo.synthetic':
            attribute['value'] = {'boolValue': False}
        if attribute['key'] == 'service.name':
            attribute['value'] = {'stringValue': 'DROP_UNMARKED_PRODUCER'}
    emit.send(endpoint, 'logs', dropped)

    for span_name in ('demo.inventory', 'demo.shipping', 'demo.notifications', 'DROP_UNKNOWN_SPAN'):
        spans = copy.deepcopy(emit.make_payloads(0)['traces'])
        resource = spans['resourceSpans'][0]
        spans['resourceSpans'] = [resource]
        resource['scopeSpans'][0]['spans'][0]['name'] = span_name
        emit.send(endpoint, 'traces', spans)

    expected = ['Synthetic request completed', 'demo.request', 'demo.request.duration', *SELF_AFTER_TRAFFIC,
                'demo.inventory', 'demo.shipping', 'demo.notifications', *filter(None, [marker])]
    wait_for(read_logs, expected, [forbidden, 'DROP_UNMARKED_PRODUCER', 'DROP_UNKNOWN_SPAN', *SELF_FORBIDDEN],
             'Collector did not apply the sample transform/filter policy')


# Values that must never reach the sink from the production profile.
SECRETS = ['SECRET_RESOURCE', 'SECRET_SCOPE', 'SECRET_USER', 'SECRET_URL', 'SECRET_SQL', 'SECRET_STATUS',
           'SECRET_EVENT', 'SECRET_METRIC', 'SECRET_TOKEN', 'SECRET_QUERY', 'SECRET_MAP', 'SECRET_TAIL',
           'SECRET_SPAN_STATE', 'SECRET_LINK_STATE', 'SECRET_LINK_ATTRIBUTE',
           'alice@example.com', 'bob@example.com', 'abcdefghijklmnopqrstuvwxyz', '4111 1111', '10.1.2.3', '987654321']


def otlp_resource(service, environment='prod', **extra):
    values = {'deployment.environment.name': environment, 'service.instance.id': 'replica-1',
              'private.payload': 'SECRET_RESOURCE', 'aiops.collector': 'SPOOF_COLLECTOR',
              'k8s.cluster.name': 'spoofed-cluster', **extra}
    if service:
        values['service.name'] = service
    return {'attributes': [emit.attribute(key, value) for key, value in values.items()]}


def otlp_scope():
    return {'name': 'production-smoke', 'version': '1.0.0', 'attributes': [emit.attribute('scope.secret', 'SECRET_SCOPE')]}


def otlp_span(resource, name, now):
    span = {'traceId': secrets.token_hex(16), 'spanId': secrets.token_hex(8), 'name': name, 'kind': 2,
            'startTimeUnixNano': str(now - 25_000_000), 'endTimeUnixNano': str(now),
            'attributes': [emit.attribute('http.route', '/orders/{id}'), emit.attribute('http.request.method', 'GET'),
                           {'key': 'http.response.status_code', 'value': {'intValue': '500'}},
                           emit.attribute('url.full', 'https://shop.example/orders/987654321?token=SECRET_URL'),
                           emit.attribute('db.statement', 'select SECRET_SQL'),
                           emit.attribute('enduser.id', 'SECRET_USER')],
            'status': {'code': 2, 'message': 'SECRET_STATUS'},
            'events': [{'timeUnixNano': str(now), 'name': 'exception',
                        'attributes': [emit.attribute('exception.message', 'SECRET_EVENT')]}]}
    return {'resourceSpans': [{'resource': resource, 'scopeSpans': [{'scope': otlp_scope(), 'spans': [span]}]}]}


def otlp_logs(resource, bodies, now):
    records = [{'timeUnixNano': str(now), 'observedTimeUnixNano': str(now), 'severityNumber': 17,
                'severityText': 'ERROR', 'traceId': secrets.token_hex(16), 'spanId': secrets.token_hex(8),
                'body': body, 'attributes': [emit.attribute('event.name', 'payment.failed'),
                                             emit.attribute('http.route', '/orders/{id}'),
                                             emit.attribute('enduser.id', 'SECRET_USER')]} for body in bodies]
    return {'resourceLogs': [{'resource': resource, 'scopeLogs': [{'scope': otlp_scope(), 'logRecords': records}]}]}


def otlp_metrics(resource, names, now):
    point = {'timeUnixNano': str(now), 'asDouble': 25.0,
             'attributes': [emit.attribute('http.route', '/orders/{id}'), emit.attribute('user.id', 'SECRET_METRIC')]}
    metrics = [{'name': name, 'unit': 'ms', 'gauge': {'dataPoints': [copy.deepcopy(point)]}} for name in names]
    return {'resourceMetrics': [{'resource': resource, 'scopeMetrics': [{'scope': otlp_scope(), 'metrics': metrics}]}]}


def production_traffic(endpoint, read_logs, marker, body_mode):
    now = time.time_ns()
    sensitive = ('Payment failed for alice@example.com token=SECRET_TOKEN_1 Authorization: Bearer '
                 'abcdefghijklmnopqrstuvwxyz card 4111 1111 1111 1111 from 10.1.2.3 GET /pay?session=SECRET_QUERY')
    bodies = [{'stringValue': sensitive}, {'stringValue': 'x' * 3000 + ' SECRET_TAIL'},
              {'kvlistValue': {'values': [emit.attribute('card', 'SECRET_MAP')]}}]
    approved = otlp_resource('orders-api')
    linked = otlp_span(approved, 'GET /orders/987654321?email=bob@example.com', now)
    span = linked['resourceSpans'][0]['scopeSpans'][0]['spans'][0]
    span['traceState'] = 'vendor=SECRET_SPAN_STATE'
    span['links'] = [{'traceId': secrets.token_hex(16), 'spanId': secrets.token_hex(8),
                      'traceState': 'vendor=SECRET_LINK_STATE',
                      'attributes': [emit.attribute('private.link', 'SECRET_LINK_ATTRIBUTE')]} for _ in range(2)]
    emit.send(endpoint, 'traces', linked)
    emit.send(endpoint, 'traces', otlp_span(otlp_resource('payments-worker'), 'POST /payments', now))
    emit.send(endpoint, 'logs', otlp_logs(approved, bodies, now))
    emit.send(endpoint, 'metrics', otlp_metrics(approved, ['http.server.request.duration', 'otelcol_spoof'], now))
    rejected = {'UNAPPROVED_SERVICE': otlp_resource('unapproved-service'),
                'WRONG_ENVIRONMENT': otlp_resource('orders-api', 'staging'),
                'DEMO_MARKED': otlp_resource('orders-api', **{'demo.synthetic': True}),
                'MISSING_SERVICE': otlp_resource(None)}
    for label, resource in rejected.items():
        emit.send(endpoint, 'traces', otlp_span(resource, label, now))
        emit.send(endpoint, 'logs', otlp_logs(resource, [{'stringValue': label}], now))
        emit.send(endpoint, 'metrics', otlp_metrics(resource, [label.lower()], now))

    expected = ['service.name: Str(orders-api)', 'service.name: Str(payments-worker)', 'GET /orders/{id}',
                span['traceId'], span['spanId'],
                'POST /payments', 'http.route: Str(/orders/{id})', 'http.response.status_code: Int(500)',
                'event.name: Str(payment.failed)', 'http.server.request.duration', 'Status message : \n',
                'service.instance.id: Str(replica-1)', *SELF_AFTER_TRAFFIC, *filter(None, [marker])]
    if body_mode == 'mask':
        expected += ['{email}', '{credential}', '{authorization}', '{number}', '{ip}', '?{query}', '[truncated]',
                     '[structured body removed by collector policy]']
    else:
        expected += ['Body: Str([body removed by collector policy])']
    forbidden = [*SECRETS, *(link['traceId'] for link in span['links']), *rejected, *(label.lower() for label in rejected),
                 'unapproved-service', 'SPOOF_COLLECTOR',
                 'spoofed-cluster', 'private.payload', 'enduser.id', 'url.full', 'db.statement', 'user.id', 'scope.secret',
                 'exception.message', *SELF_FORBIDDEN]
    wait_for(read_logs, expected, forbidden, 'Production profile leaked or admitted data')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--profile', choices=('all', 'demo', 'production'), default='all')
    args = parser.parse_args(argv)
    if args.profile in ('all', 'demo'):
        for config_path, (extra_env, marker) in CONFIGS.items():
            text = debug_config((ROOT / config_path).read_text(), config_path)
            with collector(text, extra_env, 'aks' if marker else 'container-apps') as (endpoint, read_logs):
                demo_traffic(endpoint, read_logs, marker)
            print(f'{config_path} passed: OTLP signals, filtering, loopback heartbeat, queue metrics and isolation.')
    if args.profile in ('all', 'production'):
        for platform, (extra_env, marker, body_mode) in PRODUCTION.items():
            text = debug_config(profile.render(platform, dict(POLICY, log_body=body_mode)), platform)
            with collector(text, extra_env, platform) as (endpoint, read_logs):
                production_traffic(endpoint, read_logs, marker, body_mode)
            print(f'Production {platform} profile passed: approved logs/traces/metrics, self-metrics, '
                  f'rejected producers, stripped links and trace state, {body_mode} log bodies.')


if __name__ == '__main__':
    main()
