set -e

export UV_LINK_MODE=copy
export UV_TRUSTED_HOST="$ORC_TRUSTED_HOST"
export VIRTUAL_ENV="$HOME/.venv-orc"
UV="$HOME/.local/bin/uv"
START=1
for arg in "$@"; do
    case "$arg" in
        --no-start) START= ;;
        *) echo "unknown option: $arg" >&2; exit 1 ;;
    esac
done

supervisorctl stop orc

UV_INDEX="$ORC_REGISTRY_URL/simple/" $UV pip sync /tmp/orc-requirements.txt --no-cache \
    --reinstall-package orc \
    --reinstall-package orc-extras \
    --reinstall-package orc-data

if [ "$START" ]; then
    supervisorctl start orc || true
    tail -f /var/log/orc.log
fi
