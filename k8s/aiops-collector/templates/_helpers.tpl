{{- define "aiops-collector.labels" -}}
app.kubernetes.io/part-of: rti-aiops
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/instance: {{ .Release.Name }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end }}

{{- /* Refuse namespaces the federated credential does not trust and anything but the rendered AKS profile. */}}
{{- define "aiops-collector.validate" -}}
{{- if ne .Release.Namespace .Values.workloadIdentity.namespace }}
{{- fail (printf "Install into namespace %s, the subject trusted by the collector federated credential." .Values.workloadIdentity.namespace) }}
{{- end }}
{{- $config := .Values.collectorConfig }}
{{- range list "# GENERATED production collector profile for aks." "filter/production" "transform/production, filter/link_guard, batch" "use_azure_auth: true" "endpoint: 0.0.0.0:4318" "endpoint: 0.0.0.0:13133" "set(resource.attributes[\"aiops.collector\"], \"aks\")" "value: ${env:K8S_CLUSTER_NAME}" }}
{{- if not (contains . $config) }}
{{- fail (printf "collectorConfig must be the rendered AKS production profile (missing %s)." .) }}
{{- end }}
{{- end }}
{{- range list "filter/synthetic" "transform/demo" "managed_identity_id" "debug" "client_secret" "application_key" }}
{{- if contains . $config }}
{{- fail (printf "collectorConfig must not contain %s." .) }}
{{- end }}
{{- end }}
{{- end }}
