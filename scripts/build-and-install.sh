if [ ! -f scripts/deploy.env ]; then
    echo "scripts/deploy.env missing — copy scripts/deploy.env.example and set your hosts" >&2
    exit 1
fi
. scripts/deploy.env
FULL=
NO_START=
for arg in "$@"; do
    case "$arg" in
        --full) FULL=--full ;;
        --no-start) NO_START=--no-start ;;
        *) echo "unknown option: $arg" >&2; exit 1 ;;
    esac
done

DEPLOY="${ORC_DEPLOY_USER:-root}@$ORC_DEPLOY_HOST"
CTRL="-o ControlMaster=auto -o ControlPath=/tmp/orc-ssh-%r@%h:%p -o ControlPersist=60"
REQS=$(mktemp)
trap 'rm -f "$REQS" "$REQS.json"' EXIT
# The Pi installs what upload.sh publishes and their runtime dependencies, all from the registry, so every package is pinned by version.
uv export --locked --no-dev --no-hashes --quiet --format cyclonedx1.5 --package orc --package orc-extras --package orc-data > "$REQS.json" \
    && jq -r '([.metadata.component] + .components)[] | "\(.name)==\(.version)" + (first(.properties[]? | select(.name == "uv:package:marker") | " ; " + .value) // "")' "$REQS.json" > "$REQS" \
    && sh scripts/upload.sh $FULL \
    && ssh $CTRL "$DEPLOY" true \
    && scp $CTRL "$REQS" "$DEPLOY:/tmp/orc-requirements.txt" \
    && ssh $CTRL "$DEPLOY" "ORC_REGISTRY_URL='$ORC_REGISTRY_URL' ORC_TRUSTED_HOST='$ORC_TRUSTED_HOST' bash -s -- $NO_START" < scripts/install.sh
