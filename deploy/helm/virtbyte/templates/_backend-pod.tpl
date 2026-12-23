{{- define "virtbyte.backendEnv" -}}
- name: POSTGRES_USER
  value: {{ ternary .Values.postgresql.username .Values.externalDatabase.username .Values.postgresql.enabled | quote }}
- name: POSTGRES_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ include "virtbyte.dbSecretName" . }}
      key: POSTGRES_PASSWORD
- name: POSTGRES_DB
  value: {{ ternary .Values.postgresql.database .Values.externalDatabase.database .Values.postgresql.enabled | quote }}
- name: VIRTBYTE_DATABASE_URL
{{- if .Values.postgresql.enabled }}
  value: "postgresql+asyncpg://$(POSTGRES_USER):$(POSTGRES_PASSWORD)@{{ include "virtbyte.dbHost" . }}:5432/$(POSTGRES_DB)"
{{- else }}
  value: "postgresql+asyncpg://$(POSTGRES_USER):$(POSTGRES_PASSWORD)@{{ include "virtbyte.dbHost" . }}:{{ .Values.externalDatabase.port }}/$(POSTGRES_DB)?ssl={{ .Values.externalDatabase.sslMode }}"
{{- end }}
- name: VIRTBYTE_CSRF_SECRET
  valueFrom:
    secretKeyRef:
      name: {{ include "virtbyte.appSecretName" . }}
      key: CSRF_SECRET
- name: VIRTBYTE_CONSOLE_SECRET
  valueFrom:
    secretKeyRef:
      name: {{ include "virtbyte.appSecretName" . }}
      key: CONSOLE_SECRET
- name: VIRTBYTE_BACKUP_ENCRYPTION_KEY
  valueFrom:
    secretKeyRef:
      name: {{ include "virtbyte.appSecretName" . }}
      key: BACKUP_ENCRYPTION_KEY
{{- if or .Values.oidc.existingSecret .Values.oidc.clientSecret }}
- name: VIRTBYTE_OIDC_CLIENT_SECRET
  valueFrom:
    secretKeyRef:
      name: {{ .Values.oidc.existingSecret | default (include "virtbyte.appSecretName" .) }}
      key: OIDC_CLIENT_SECRET
{{- end }}
{{- end -}}

{{- define "virtbyte.backendVolumeMounts" -}}
- name: tmp
  mountPath: /tmp
{{- if .Values.imageStorage.enabled }}
- name: images
  mountPath: /var/lib/virtbyte/image-volume
{{- end }}
{{- if .Values.pki.existingSecret }}
- name: pki
  mountPath: /etc/virtbyte/pki
  readOnly: true
{{- end }}
{{- if .Values.monitoring.metricsSecretName }}
- name: metrics-token
  mountPath: /etc/virtbyte/metrics
  readOnly: true
{{- end }}
{{- end -}}

{{- define "virtbyte.backendVolumes" -}}
- name: tmp
  emptyDir: {}
{{- if .Values.imageStorage.enabled }}
- name: images
  persistentVolumeClaim:
    claimName: {{ .Values.imageStorage.existingClaim | default (printf "%s-images" (include "virtbyte.fullname" .)) }}
{{- end }}
{{- if .Values.pki.existingSecret }}
- name: pki
  secret:
    secretName: {{ .Values.pki.existingSecret }}
    defaultMode: 0400
{{- end }}
{{- if .Values.monitoring.metricsSecretName }}
- name: metrics-token
  secret:
    secretName: {{ .Values.monitoring.metricsSecretName }}
    defaultMode: 0440
{{- end }}
{{- end -}}
