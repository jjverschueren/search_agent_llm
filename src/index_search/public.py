"""Public demo mode helpers.

Only used when PUBLIC_MODE=true. The service runs behind a proxy that injects
a shared-secret header, the forwarded public host, and the visitor IP.
"""

PROXY_HEADER = "x-demo-proxy-secret"
CLIENT_IP_HEADER = "x-demo-client-ip"
FORWARDED_HOST_HEADER = "x-demo-host"
