#!/usr/bin/env python3
"""Render a reviewed production collector profile from the pinned demo base, offline.

The demo files stay unchanged. This replaces only the demo producer selector,
demo transform, sizing and batching with an approved-service admission filter
and data minimization. Receivers, self-monitoring and exporters are inherited.
"""

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
BASES = {
    'container-apps': 'collector/cloud.yaml',
    'aks': 'k8s/otel-demo/files/collector.yaml',
}
INHERITED = {
    'container-apps': ['filter/self', 'transform/self'],
    'aks': ['filter/self', 'transform/self', 'resource/k8s'],
}
DEMO_PIPELINE = {
    'container-apps': '[memory_limiter, filter/synthetic, transform/demo, batch]',
    'aks': '[memory_limiter, filter/synthetic, resource/k8s, transform/demo, batch]',
}
PIPELINE = {
    'container-apps': '[memory_limiter, filter/production, transform/production, batch]',
    'aks': '[memory_limiter, filter/production, resource/k8s, transform/production, batch]',
}
TRACE_PIPELINE = {platform: pipeline.replace(', batch]', ', filter/link_guard, batch]')
                  for platform, pipeline in PIPELINE.items()}
TRACE_PREFIX = '    traces:\n      receivers: [otlp]\n      processors: '
AUTH = {'container-apps': 'managed_identity_id: ${env:AZURE_CLIENT_ID}', 'aks': 'use_azure_auth: true'}
RESOURCE = ['service.name', 'service.namespace', 'service.version', 'service.instance.id', 'deployment.environment.name']
K8S = ['k8s.cluster.name', 'k8s.namespace.name', 'k8s.deployment.name', 'k8s.pod.name', 'k8s.node.name']
SPAN = ['http.request.method', 'http.route', 'http.response.status_code', 'rpc.system', 'rpc.service', 'rpc.method',
        'rpc.grpc.status_code', 'db.system', 'db.system.name', 'db.operation.name', 'messaging.system',
        'messaging.operation.type', 'error.type', 'peer.service']
LOG = ['event.name', 'error.type', 'exception.type', 'http.request.method', 'http.route', 'http.response.status_code']
METRIC = ['http.request.method', 'http.route', 'http.response.status_code', 'rpc.method', 'rpc.grpc.status_code',
          'error.type']
POLICY_KEYS = {'environment', 'services', 'resource_attributes', 'span_attributes', 'log_attributes',
               'metric_attributes', 'log_body'}
SERVICE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}')
ENVIRONMENT = re.compile(r'[a-z0-9][a-z0-9-]{0,31}')
ATTRIBUTE = re.compile(r'[a-z][a-z0-9_]*(?:[.-][a-z0-9_]+)*')
# Opt-in attribute keys that commonly carry identities, secrets, payloads or raw locations.
SENSITIVE = re.compile(r'(?:^|[._-])(?:password|passwd|pwd|secret|token|key|auth|authorization|cookie|session|'
                       r'credential|signature|sig|ssn|email|phone|address|ip|user|enduser|username|card|iban|'
                       r'account|body|payload|query|statement|url|uri|path|header|headers|message|stacktrace|'
                       r'original|text|args|argv|command|baggage)s?(?:[._-]|$)')
REDACTED_BODY = '[body removed by collector policy]'
MAX_VALUE = 256
MAX_BODY = 2048
# RE2 patterns for best-effort masking; OTTL string escaping doubles each backslash.
MASKS = [
    (r'eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}', '{jwt}'),
    (r'(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}', '{authorization}'),
    (r'(?i)(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|client[_-]?secret|accountkey|'
     r'sharedaccesskey|signature|sig)\s*[=:]\s*[^\s&;,]+', '{credential}'),
    (r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}', '{email}'),
    (r'\?[A-Za-z0-9_.~%-]+=[^\s#]*', '?{query}'),
    (r'\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b', '{ip}'),
    (r'\b(?:[0-9][ -]?){12,18}[0-9]\b', '{number}'),
]


class ProfileError(ValueError):
    pass


def ottl(value):
    return json.dumps(value)


def keys(values):
    return '[' + ', '.join(ottl(value) for value in values) + ']'


def attributes(policy, name, base):
    extra = policy.get(name, [])
    if not isinstance(extra, list) or len(extra) > 32:
        raise ProfileError(f'{name} must be a list of at most 32 attribute keys.')
    for key in extra:
        if not isinstance(key, str) or len(key) > 128 or not ATTRIBUTE.fullmatch(key):
            raise ProfileError(f'Invalid attribute key in {name}.')
        if SENSITIVE.search(key) or key.startswith(('demo.', 'aiops.')):
            raise ProfileError(f'{name} cannot opt in {key}; it is reserved or commonly carries sensitive values.')
    return list(dict.fromkeys(base + extra))


def load_policy(policy):
    if not isinstance(policy, dict) or policy.keys() - POLICY_KEYS:
        raise ProfileError('Unrecognized policy settings. Check the policy keys before rendering.')
    environment = policy.get('environment')
    if not isinstance(environment, str) or not ENVIRONMENT.fullmatch(environment) or environment == 'demo':
        raise ProfileError('Specify the approved non-demo deployment.environment.name.')
    services = policy.get('services')
    if not isinstance(services, list) or not 1 <= len(services) <= 200:
        raise ProfileError('Specify between 1 and 200 approved service.name values.')
    for service in services:
        if not isinstance(service, str) or not SERVICE.fullmatch(service) or service.lower() == 'otel-collector':
            raise ProfileError('Service names must be stable identifiers and cannot impersonate the collector.')
    if len(set(services)) != len(services):
        raise ProfileError('Service names must be unique.')
    body = policy.get('log_body', 'remove')
    if body not in ('remove', 'mask'):
        raise ProfileError('log_body must be remove (default) or mask.')
    return dict(environment=environment, services=sorted(services), log_body=body,
                resource=attributes(policy, 'resource_attributes', RESOURCE),
                span=attributes(policy, 'span_attributes', SPAN),
                log=attributes(policy, 'log_attributes', LOG),
                metric=attributes(policy, 'metric_attributes', METRIC))


def sections(text):
    parts, current = {}, None
    for line in text.splitlines(keepends=True):
        if line.strip() and not line[0].isspace() and not line.startswith('#'):
            match = re.fullmatch(r'([a-z_]+):\s*', line)
            if not match:
                raise ProfileError('Unexpected top-level collector setting; review the renderer.')
            current = match.group(1)
            parts[current] = line
        elif current:
            parts[current] += line
    return parts


def entries(section):
    """Split a top-level section into two-space keys, attaching preceding comments."""
    found, pending, current = {}, '', None
    for line in section.splitlines(keepends=True)[1:]:
        if line.startswith('  #'):
            pending += line
            continue
        match = re.match(r'  ([A-Za-z0-9_/.-]+):\s*$', line)
        if match:
            current = match.group(1)
            found[current] = pending + line
            pending = ''
        elif current and (line.startswith('    ') or not line.strip()):
            found[current] += line
        else:
            raise ProfileError('Unexpected collector base structure; review the renderer.')
    return found


def statement(text):
    return "          - '" + text + "'\n"


def processors(platform, policy, inherited):
    resource = policy['resource'] + (K8S if platform == 'aks' else [])
    services = ' and '.join(f'resource.attributes["service.name"] != {ottl(name)}' for name in policy['services'])
    rejected = (f'resource.attributes["demo.synthetic"] != nil or resource.attributes["deployment.environment.name"] '
                f'!= {ottl(policy["environment"])} or ({services})')
    common = [f'keep_keys(resource.attributes, {keys(resource)})',
              f'truncate_all(resource.attributes, {MAX_VALUE})',
              'keep_keys(instrumentation_scope.attributes, [])']
    # In 0.141.0 accessLinks clears the destination before copying a typed SpanLinkSlice.
    # Self-assignment therefore empties the slice; a literal [] is silently ignored.
    # Keep the independent post-transform guard in case that setter ever changes.
    span = common + [f'keep_keys(attributes, {keys(policy["span"])})', f'truncate_all(attributes, {MAX_VALUE})',
                     'set(trace_state, "")', 'set(links, links) where Len(links) > 0',
                     'set(status.message, "")', r'replace_pattern(name, "\\?.*", "")',
                     f'replace_pattern(name, {ottl(MASKS[3][0])}, "{{email}}")',
                     r'replace_pattern(name, "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", "{id}")',
                     r'replace_pattern(name, "/[0-9]+", "/{id}")']
    log = common + [f'keep_keys(attributes, {keys(policy["log"])})', f'truncate_all(attributes, {MAX_VALUE})']
    if policy['log_body'] == 'remove':
        log.append(f'set(body, {ottl(REDACTED_BODY)}) where body != nil')
    else:
        log.append('set(body, "[structured body removed by collector policy]") where body != nil and not IsString(body)')
        log += [f'replace_pattern(body, {ottl(pattern)}, {ottl(replacement)})' for pattern, replacement in MASKS]
        log.append(f'set(body, Concat([Substring(body, 0, {MAX_BODY}), "[truncated]"], "")) '
                   f'where IsString(body) and Len(body) > {MAX_BODY}')
    metric = common + [f'keep_keys(attributes, {keys(policy["metric"])})', f'truncate_all(attributes, {MAX_VALUE})']
    text = ('processors:\n'
            '  # Derived from the container memory limit (Container Apps 1 GiB, AKS chart limit).\n'
            '  memory_limiter:\n    check_interval: 1s\n    limit_percentage: 75\n    spike_limit_percentage: 20\n')
    text += ''.join(inherited[name] for name in INHERITED[platform] if name != 'resource/k8s')
    text += ('  # Admission policy for approved producers. It is not authentication: keep the\n'
             '  # receiver internal and restrict producers with network and identity controls.\n'
             '  filter/production:\n    error_mode: propagate\n    traces:\n      span:\n'
             f"        - '{rejected}'\n      spanevent:\n        - 'true'\n"
             f"    logs:\n      log_record:\n        - '{rejected}'\n"
             f"    metrics:\n      metric:\n        - '{rejected}'\n        - 'IsMatch(name, \"^otelcol_\")'\n")
    if platform == 'aks':
        text += inherited['resource/k8s']
    text += ('  # Data minimization: allowlisted keys only, bounded values and no raw payloads by default.\n'
             '  # Attribute values are not inspected; keep sensitive data out of allowlisted keys.\n'
             '  transform/production:\n    error_mode: propagate\n'
             '    trace_statements:\n      - context: span\n        statements:\n' + ''.join(map(statement, span)) +
             '    log_statements:\n      - context: log\n        statements:\n' + ''.join(map(statement, log)) +
             '    metric_statements:\n      - context: datapoint\n        statements:\n' + ''.join(map(statement, metric)) +
             '  # Never export residual link payloads or vendor trace state.\n'
             '  filter/link_guard:\n    error_mode: propagate\n    traces:\n      span:\n'
             '        - \'Len(links) > 0 or trace_state != ""\'\n'
             '  # Continuous production traffic: fewer, larger managed ingestion calls.\n'
             '  batch:\n    timeout: 5s\n    send_batch_size: 1024\n    send_batch_max_size: 2048\n\n')
    return text


def render(platform, policy, base_text=None):
    if platform not in BASES:
        raise ProfileError('Platform must be container-apps or aks.')
    policy = load_policy(policy)
    base = base_text if base_text is not None else (ROOT / BASES[platform]).read_text(encoding='utf-8')
    parts = sections(base)
    if list(parts) != ['extensions', 'receivers', 'processors', 'exporters', 'service']:
        raise ProfileError('Unexpected collector base sections; review the renderer.')
    inherited = entries(parts['processors'])
    expected = {'memory_limiter', 'filter/synthetic', 'transform/demo', 'batch', *INHERITED[platform]}
    if set(inherited) != expected:
        raise ProfileError('Unexpected collector base processors; review the renderer.')
    service = parts['service']
    if service.count('processors: ' + DEMO_PIPELINE[platform]) != 3:
        raise ProfileError('Unexpected collector base pipelines; review the renderer.')
    service = service.replace('processors: ' + DEMO_PIPELINE[platform], 'processors: ' + PIPELINE[platform])
    service = service.replace(TRACE_PREFIX + PIPELINE[platform], TRACE_PREFIX + TRACE_PIPELINE[platform])
    digest = hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()
    header = (f'# GENERATED production collector profile for {platform}. Do not edit by hand.\n'
              f'# Base {BASES[platform]} sha256:{hashlib.sha256(base.encode()).hexdigest()}\n'
              f'# Normalized policy sha256:{digest}; log bodies: {policy["log_body"]}.\n'
              '# Renderer: scripts/render-collector-profile.py. Review, validate with the pinned\n'
              '# collector and keep this environment-specific file private.\n')
    text = header + ''.join([parts['extensions'], parts['receivers'], processors(platform, policy, inherited),
                             parts['exporters'], service])
    check(platform, text)
    return text


def check(platform, text):
    required = ['      http:\n        endpoint: 0.0.0.0:4318\n', '  health_check:\n    endpoint: 0.0.0.0:13133\n',
                "- targets: ['127.0.0.1:8888']", 'host: 127.0.0.1\n', AUTH[platform],
                f'set(resource.attributes["aiops.collector"], "{platform}")',
                'exporters: [azuredataexplorer/self]', TRACE_PREFIX + TRACE_PIPELINE[platform]]
    forbidden = ['filter/synthetic', 'transform/demo', 'debug', '0.0.0.0:8888', 'client_secret', 'application_key',
                 AUTH['aks' if platform == 'container-apps' else 'container-apps']]
    exporters = re.findall(r'^  ([a-z/_]+):\s*$', sections(text)['exporters'], re.M)
    if (any(item not in text for item in required) or any(item in text for item in forbidden)
            or sorted(exporters) != ['azuredataexplorer', 'azuredataexplorer/self']
            or text.count('processors: ' + PIPELINE[platform]) != 2):
        raise ProfileError('Rendered profile failed its production invariants.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--platform', required=True, choices=sorted(BASES))
    parser.add_argument('--policy', required=True, type=Path, help='Private *.local.json producer policy.')
    parser.add_argument('--output', required=True, type=Path, help='Private *.local.yaml output path.')
    args = parser.parse_args(argv)
    if not args.policy.name.endswith('.local.json') or not args.output.name.endswith('.local.yaml'):
        parser.error('Use a private *.local.json policy and a git-ignored *.local.yaml output.')
    policy = json.loads(args.policy.read_text(encoding='utf-8-sig'))
    text = render(args.platform, policy)
    args.output.write_text(text, encoding='utf-8', newline='\n')
    print(f'Rendered {args.platform} profile for {len(policy["services"])} service(s) in '
          f'{policy["environment"]}; output sha256:{hashlib.sha256(text.encode()).hexdigest()}')


if __name__ == '__main__':
    try:
        main()
    except (ProfileError, OSError, json.JSONDecodeError) as exc:
        sys.exit(f'Collector profile not rendered: {exc}')
