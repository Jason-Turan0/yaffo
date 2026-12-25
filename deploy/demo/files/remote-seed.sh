#!/bin/sh
# Runs ON the demo VM — uploaded and invoked by deploy/demo/seed-prod.sh, not
# meant to be run directly. Mirrors deploy/demo/seed-local.sh's logic against
# compose.prod.yml and the production /var/lib/yaffo-demo paths, using the
# seed scripts and fixture media seed-prod.sh has already placed here.
set -eu

DATA_ROOT=/var/lib/yaffo-demo
SEED_DIR="$DATA_ROOT/deploy/seed"
COMPOSE_BIN="$DATA_ROOT/bin/docker-compose"
# Keeps the 1.5 GB photo search model between runs.
MODELS_DIR="$DATA_ROOT/seed-models"

compose() {
    "$COMPOSE_BIN" --env-file "$DATA_ROOT/deploy/.env" -f "$DATA_ROOT/deploy/compose.prod.yml" "$@"
}

seed_mounts="-v $SEED_DIR/seed_demo.py:/mnt/seed_demo.py:ro \
    -v $SEED_DIR/seed_database.py:/mnt/seed_database.py:ro \
    -v $SEED_DIR/bennett_face_assignments.json:/mnt/bennett_face_assignments.json:ro \
    -v $SEED_DIR/scripts/__init__.py:/mnt/scripts/__init__.py:ro \
    -v $SEED_DIR/scripts/seed_automations.py:/mnt/scripts/seed_automations.py:ro"

# These runs index photos while the demo is down, so they may use more CPU than it does.
export YAFFO_CPUS=1.8

run_seed() {
    service="$1"
    role="$2"
    echo "Seeding $service (role=$role)..."
    # shellcheck disable=SC2086
    compose run --rm -T -e YAFFO_DEMO_MODE=0 $seed_mounts "$service" \
        python /mnt/seed_demo.py seed --role "$role"
}

run_label() {
    service="$1"
    echo "Labeling photos on $service..."
    # Loads the photo search model, which needs about 2 GB: more than a demo container
    # normally gets. The image leaves the model out and its asset folder is read-only,
    # so the model is kept in a folder on the host.
    # shellcheck disable=SC2086
    YAFFO_MEM_LIMIT=2500m compose run --rm -T -e YAFFO_DEMO_MODE=0 $seed_mounts \
        -v "$MODELS_DIR:/opt/yaffo-assets/models/siglip2" "$service" \
        python /mnt/seed_demo.py label
}

# The VM has 4 GB: make room for the search model.
compose stop demo-a demo-b
mkdir -p "$MODELS_DIR"
chown 10001:10001 "$MODELS_DIR"

if [ "${1:-}" = "--fresh" ]; then
    for device in a b; do
        if [ ! -d "$DATA_ROOT/golden/$device" ]; then
            echo "No golden/$device to fall back on; save a golden state before --fresh" >&2
            exit 1
        fi
    done
    echo "Clearing both devices' data..."
    find "$DATA_ROOT/a" "$DATA_ROOT/b" -mindepth 1 -delete
fi

run_seed demo-a source
run_seed demo-b receiver
run_label demo-a
run_label demo-b

identity_field() {
    python3 -c "import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])" "$1" "$2"
}

a_json="$DATA_ROOT/identities/a/device-id.json"
b_json="$DATA_ROOT/identities/b/device-id.json"
a_device_id=$(identity_field "$a_json" device_id)
a_pubkey=$(identity_field "$a_json" pubkey)
a_name=$(identity_field "$a_json" display_name)
b_device_id=$(identity_field "$b_json" device_id)
b_pubkey=$(identity_field "$b_json" pubkey)
b_name=$(identity_field "$b_json" display_name)

echo "Pairing demo-a -> demo-b ($b_name)..."
# shellcheck disable=SC2086
compose run --rm -T -e YAFFO_DEMO_MODE=0 $seed_mounts demo-a \
    python /mnt/seed_demo.py pair --role source \
    --peer-device-id "$b_device_id" --peer-pubkey "$b_pubkey" --peer-display-name "$b_name"

echo "Pairing demo-b -> demo-a ($a_name)..."
# shellcheck disable=SC2086
compose run --rm -T -e YAFFO_DEMO_MODE=0 $seed_mounts demo-b \
    python /mnt/seed_demo.py pair --role receiver \
    --peer-device-id "$a_device_id" --peer-pubkey "$a_pubkey" --peer-display-name "$a_name"

unset YAFFO_CPUS
compose up -d demo-a demo-b

echo
echo "Seeding complete. Next: deploy/demo/save-golden-prod.sh"
