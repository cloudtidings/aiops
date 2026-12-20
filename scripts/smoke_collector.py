#!/usr/bin/env python3
"""Run the cloud and AKS processors against a debug sink with no Azure access required."""

import copy
import importlib.util
import os
from pathlib import Path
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
spec = importlib.util.spec_from_file_location('demo_emit', ROOT / 'demo/emit.py')
emit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(emit)


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True, stderr=subprocess.STDOUT).strip()


def local_address():
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        return f'127.0.0.1:{listener.getsockname()[1]}'


def run(config_path, extra_env, marker):
    cloud = (ROOT / config_path).read_text()
    prefix, _, exporter_and_service = cloud.partition('\nexporters:\n')
    _, separator, service = exporter_and_service.partition('\nservice:\n')
    if not separator:
        raise RuntimeError(f'{config_path} structure changed; review smoke configuration')
    # Preserve receivers, processors, and env: config loading. Replace only the
    # remote sink so this test cannot write to a cloud database.
    config = prefix.replace('scrape_interval: 30s', 'scrape_interval: 2s\n          scrape_timeout: 1s')
    config += '\nexporters:\n  debug:\n    verbosity: detailed\n    sending_queue:\n      enabled: true\n'
    config += '  debug/self:\n    verbosity: detailed\n    sending_queue:\n      enabled: true\n\nservice:\n'
    config += service.replace('azuredataexplorer', 'debug')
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
                'data_type: Str(traces)', 'service.instance.id: Str(',
                'aiops.collector: Str(' + ('aks' if marker else 'container-apps') + ')']
        while True:
            logs = read_logs()
            if all(item in logs for item in idle):
                break
            if time.monotonic() > deadline:
                raise RuntimeError(f'Missing idle collector evidence: {[item for item in idle if item not in logs]}')
            time.sleep(0.5)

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

        deadline = time.monotonic() + 15
        while True:
            logs = read_logs()
            expected = ['Synthetic request completed', 'demo.request', 'demo.request.duration',
                        *(f'otelcol_exporter_send_failed_{suffix}' for suffix in ('spans', 'metric_points', 'log_records')),
                        'otelcol_receiver_refused_spans',
                        'demo.inventory', 'demo.shipping', 'demo.notifications', *filter(None, [marker])]
            if all(item in logs for item in expected):
                break
            if time.monotonic() > deadline:
                raise RuntimeError(f'Missing debug evidence: {[item for item in expected if item not in logs]}')
            time.sleep(0.5)
        if any(value in logs for value in (forbidden, 'DROP_UNMARKED_PRODUCER', 'DROP_UNKNOWN_SPAN',
                                           'otelcol_spoof', 'exporter: Str(debug/self)', 'otelcol_process_cpu')):
            raise RuntimeError('Collector did not apply the sample transform/filter policy')
        print(f'{config_path} passed: OTLP signals, filtering, loopback heartbeat, queue metrics and isolation.')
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


def main():
    for config_path, (extra_env, marker) in CONFIGS.items():
        run(config_path, extra_env, marker)


if __name__ == '__main__':
    main()
