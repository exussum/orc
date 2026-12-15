set -e

export UV_LINK_MODE=copy
export UV_TRUSTED_HOST="$ORC_TRUSTED_HOST"
export VIRTUAL_ENV="$HOME/.venv-orc"
UV="$HOME/.local/bin/uv"
if [ $# -gt 0 ]; then
    echo "unknown option: $1" >&2; exit 1
fi

supervisorctl stop orc

UV_INDEX="$ORC_REGISTRY_URL/simple/" $UV pip sync /tmp/orc-requirements.txt --no-cache \
    --reinstall-package orc \
    --reinstall-package orc-extras \
    --reinstall-package orc-data

supervisorctl start orc || true

tail -f /var/log/orc.log
