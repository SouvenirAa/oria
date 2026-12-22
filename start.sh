#!/bin/sh
set -eu
cd "$(dirname "$0")"
mode=demo
if [ "${1:-}" = full ]; then
    mode=full
    shift
    if [ -n "${ORIA_DATASET_DIR:-}" ]; then
        ORIA_DATASET_DIR=$(cd "$ORIA_DATASET_DIR" && pwd -P)
        export ORIA_DATASET_DIR ORIA_DATASET_LOCAL=1
    elif [ -z "${ORIA_DATASET_REPO:-}" ]; then
        origin=$(git config --get remote.origin.url 2>/dev/null || true)
        ORIA_DATASET_REPO=$(printf '%s\n' "$origin" | sed -nE 's#^(https://github\.com/|git@github\.com:|ssh://git@github\.com/)([a-zA-Z0-9_-]+/[a-zA-Z0-9._-]+)/?$#\2#p' | sed 's/\.git$//')
        export ORIA_DATASET_REPO
    fi
fi
config=deploy/.env.$mode
if [ ! -e "$config" ]; then
    [ "${1:-}" != stop ] || { echo "No local $mode configuration found." >&2; exit 1; }
    umask 077
    secret() { head -c 32 /dev/urandom | base64 | tr '/+' '_-'; }
    (
        set -C
        {
            echo 'ORIA_DEMO_DEEPSEEK_KEY='
            echo "ORIA_DEMO_DB_PASSWORD=$(secret | tr -d '=')"
            echo "ORIA_DEMO_ACCESS_TOKEN=$(secret | tr -d '=')"
            echo "ORIA_DEMO_ENCRYPTION_KEY=$(secret)"
            if [ "$mode" = full ]; then
                printf '%s\n' ORIA_FULL_RETRIEVAL_CALLS=0 ORIA_FULL_EMBEDDING_KEY= ORIA_FULL_RERANK_KEY=
            fi
        } > "$config"
    )
fi
compose() {
    if [ "$mode" = full ]; then set -- -f compose.full.yaml "$@"; fi
    docker compose -p "oria-$mode" --env-file "$config" -f compose.yaml -f compose.demo.yaml "$@"
}
case "${1:-}" in
    stop) compose stop ;;
    '') if [ "$mode" = full ]; then echo 'First full import may take several minutes. Watch: docker logs -f oria-full-init-1'; fi
        compose up --build -d --wait
        endpoint=$(compose port frontend 80)
        echo "Oria is ready at http://$endpoint/"
        echo "Use Model Management in the app or fill ORIA_DEMO_DEEPSEEK_KEY in $config and start again." ;;
    *) echo "Usage: sh start.sh [full] [stop]" >&2; exit 1 ;;
esac
