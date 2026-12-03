{{/* One CronJob per pipeline. Args: root, name, cfg (values block), script, env (yaml list items), extraMounts/extraVolumes (yaml) */}}
{{- define "crm.cronjob" -}}
apiVersion: batch/v1
kind: CronJob
metadata:
  name: {{ .name }}
  annotations:
    argocd.argoproj.io/sync-wave: "2"
spec:
  schedule: {{ .cfg.schedule | quote }}
  concurrencyPolicy: Forbid
  successfulJobsHistoryLimit: 3
  failedJobsHistoryLimit: 3
  jobTemplate:
    spec:
      backoffLimit: 0
      activeDeadlineSeconds: 600
      template:
        spec:
          restartPolicy: Never
          containers:
            - name: sync
              image: {{ .cfg.image }}
              imagePullPolicy: {{ .cfg.imagePullPolicy }}
              command: ["python3", "-I", "/script/{{ .script }}", "--tick"]
              env:
                - {name: TWENTY_URL, value: "http://{{ .root.Values.twenty.fullnameOverride }}-server.{{ .root.Release.Namespace }}.svc:3000"}
                - {name: TWENTY_PUBLIC_URL, value: {{ .root.Values.twenty.server.env.SERVER_URL | quote }}}
                - {name: SYNC_INTERVAL_MINUTES, value: {{ .cfg.intervalMinutes | quote }}}
                - name: TWENTY_API_KEY
                  valueFrom: {secretKeyRef: {name: {{ .root.Values.twentyApiSecret }}, key: TWENTY_API_KEY}}
                {{- with .cfg.proxy }}
                - {name: HTTPS_PROXY, value: {{ . | quote }}}
                - {name: NO_PROXY, value: "{{ $.root.Values.twenty.fullnameOverride }}-server,.svc,.cluster.local,localhost"}
                {{- end }}
{{ .env | indent 16 }}
              resources:
                {{- toYaml .cfg.resources | nindent 16 }}
              securityContext:
                allowPrivilegeEscalation: false
                capabilities: {drop: [ALL]}
              volumeMounts:
                - {name: script, mountPath: /script}
{{ .mounts | indent 16 }}
          volumes:
            - name: script
              configMap: {name: crm-scripts}
{{ .volumes | indent 12 }}
{{- end }}
