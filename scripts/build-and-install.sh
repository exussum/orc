if [ ! -f scripts/deploy.env ]; then
    echo "scripts/deploy.env missing — copy scripts/deploy.env.example and set your hosts" >&2
    exit 1
fi
. scripts/deploy.env
FULL=
NO_RESTART=
for arg in "$@"; do
    case "$arg" in
        --full) FULL=--full ;;
        --no-restart) NO_RESTART=--no-restart ;;
        *) echo "unknown option: $arg" >&2; exit 1 ;;
    esac
done

DEPLOY="${ORC_DEPLOY_USER:-root}@$ORC_DEPLOY_HOST"
CTRL="-o ControlMaster=auto -o ControlPath=/tmp/orc-ssh-%r@%h:%p -o ControlPersist=60"
REQS=$(mktemp)
trap 'rm -f "$REQS"' EXIT
# The registry serves the git and workspace packages, so they are pinned by version instead of by source.
uv export --locked --no-emit-workspace --no-hashes --quiet | grep -v ' @ ' > "$REQS" \
    && python3 -I -c 'import tomllib; [print(p["name"] + "==" + p["version"]) for p in tomllib.load(open("uv.lock", "rb"))["package"] if "registry" not in p["source"]]' >> "$REQS" \
    && sh scripts/upload.sh $FULL \
    && ssh $CTRL "$DEPLOY" true \
    && scp $CTRL "$REQS" "$DEPLOY:/tmp/orc-requirements.txt" \
    && ssh $CTRL "$DEPLOY" "ORC_REGISTRY_URL='$ORC_REGISTRY_URL' ORC_TRUSTED_HOST='$ORC_TRUSTED_HOST' bash -s -- $NO_RESTART" < scripts/install.sh
