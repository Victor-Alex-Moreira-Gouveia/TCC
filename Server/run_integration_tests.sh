#!/bin/sh
set -eu
umask 077

SERVER_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$SERVER_DIR"

if ! command -v docker >/dev/null 2>&1; then
    echo 'Docker CLI não encontrado; nenhum teste foi executado.' >&2
    exit 2
fi

DOCKER_CONTEXT_NAME=$(python3 "$SERVER_DIR/test_docker_preflight.py" assert-local)
DOCKER_CONTEXT="$DOCKER_CONTEXT_NAME"
export DOCKER_CONTEXT

TEST_RUN_ID=$(python3 -c 'import uuid; print(uuid.uuid4().hex)')
APPROVAL_TEST_PROJECT="tcc-approval-test-${TEST_RUN_ID}"
export TEST_RUN_ID APPROVAL_TEST_PROJECT

compose() {
    docker --context "$DOCKER_CONTEXT_NAME" compose --env-file /dev/null \
        --project-name "$APPROVAL_TEST_PROJECT" \
        --file "$SERVER_DIR/compose.test.yaml" "$@"
}

CONFIG_FILE=$(mktemp "${TMPDIR:-/tmp}/tcc-compose-test-config.XXXXXX")
cleanup_temp() {
    rm -f "$CONFIG_FILE"
}
trap cleanup_temp EXIT HUP INT TERM

compose config --format json >"$CONFIG_FILE"
python3 "$SERVER_DIR/test_docker_preflight.py" static \
    "$CONFIG_FILE" "$APPROVAL_TEST_PROJECT" "$TEST_RUN_ID"
python3 "$SERVER_DIR/test_docker_preflight.py" assert-absent \
    "$APPROVAL_TEST_PROJECT" "$TEST_RUN_ID"

cleanup_resources() {
    exit_code=$?
    trap - EXIT HUP INT TERM
    if python3 "$SERVER_DIR/test_docker_preflight.py" verify-cleanable \
        "$APPROVAL_TEST_PROJECT" "$TEST_RUN_ID"; then
        if compose down --volumes --remove-orphans; then
            if ! python3 "$SERVER_DIR/test_docker_preflight.py" remove-images \
                "$APPROVAL_TEST_PROJECT" "$TEST_RUN_ID"; then
                exit_code=1
            fi
        else
            echo 'Limpeza recusada: o Compose não removeu os recursos do projeto temporário.' >&2
            exit_code=1
        fi
    else
        echo 'Limpeza recusada: a propriedade de todos os recursos do projeto não foi comprovada.' >&2
        exit_code=1
    fi
    cleanup_temp
    exit "$exit_code"
}
trap cleanup_resources EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

compose build db app test-runner
if ! compose up --detach --wait --wait-timeout 180 db app; then
    echo 'Inicialização isolada falhou; exibindo somente logs do projeto temporário.' >&2
    compose logs --no-color db app >&2 || true
    exit 1
fi

DB_CONTAINER=$(compose ps --quiet db)
APP_CONTAINER=$(compose ps --quiet app)
if [ -z "$DB_CONTAINER" ] || [ -z "$APP_CONTAINER" ]; then
    echo 'Preflight interrompido: os containers esperados não foram criados.' >&2
    exit 2
fi

python3 "$SERVER_DIR/test_docker_preflight.py" live \
    "$APPROVAL_TEST_PROJECT" "$TEST_RUN_ID" "$DB_CONTAINER" "$APP_CONTAINER"
DB_HOSTNAME=$(docker inspect --format '{{.Config.Hostname}}' "$DB_CONTAINER")

compose run --rm --no-deps \
    --env EXPECTED_COMPOSE_PROJECT="$APPROVAL_TEST_PROJECT" \
    --env EXPECTED_DB_HOSTNAME="$DB_HOSTNAME" \
    test-runner python test_preflight.py

compose run --rm --no-deps \
    --env EXPECTED_COMPOSE_PROJECT="$APPROVAL_TEST_PROJECT" \
    --env EXPECTED_DB_HOSTNAME="$DB_HOSTNAME" \
    --env TEST_ISOLATION_PREFLIGHT=passed \
    test-runner pytest -q test_crud.py test_animal_approval_api.py test_animal_approval_migration.py
