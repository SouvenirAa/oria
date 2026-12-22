#!/bin/sh
set -eu
# Only the loopback-bound integration proxy may supply its existing account identity.
guard=/etc/nginx/local-access-guard.conf
identity=/etc/nginx/conf.d/00-local-identity.conf
: > "$guard"
printf 'map $http_authorization $oria_authorization { default $http_authorization; }\n' > "$identity"
if [ "${ORIA_LOCAL_ACCESS_ENABLED:-0}" = 1 ]; then
    [ "${ORIA_RUNTIME_ENVIRONMENT:-}" = integration ] || { echo 'Local access requires integration' >&2; exit 1; }
    case "${ORIA_LOCAL_ACCESS_TOKEN:-}" in ''|*[!a-zA-Z0-9_-]*) echo 'Invalid local identity configuration' >&2; exit 1;; esac
    [ "${#ORIA_LOCAL_ACCESS_TOKEN}" -ge 24 ] || exit 1
    umask 077
    printf 'map $http_authorization $oria_authorization { default $http_authorization; "" "Bearer %s"; }\n' "$ORIA_LOCAL_ACCESS_TOKEN" > "$identity"
    cat > "$guard" <<'GUARD'
if ($host !~ ^(127\.0\.0\.1|localhost)$) { return 403; }
if ($http_sec_fetch_site = cross-site) { return 403; }
if ($http_origin !~ "^(|http://(127\.0\.0\.1|localhost)(:[0-9]+)?)$") { return 403; }
GUARD
    printf "window.ORIA_CONFIG=Object.freeze({apiBase:'/api',authMode:'local',environment:'integration'});\n" > /usr/share/nginx/html/config.js
fi
