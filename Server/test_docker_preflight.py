#!/usr/bin/env python3
"""Host-side ownership and isolation checks for the disposable test Compose."""

import json
import os
import subprocess
import sys
from pathlib import Path


PROJECT_LABEL = "com.docker.compose.project"
RUN_LABEL = "com.tcc.test_run_id"
ALLOWED_SERVICES = {"db", "app", "test-runner"}


def fail(message):
    raise SystemExit(f"Preflight Docker recusado: {message}")


def docker_json(*args):
    result = subprocess.run(
        ["docker", *args], check=False, capture_output=True, text=True
    )
    if result.returncode:
        fail("não foi possível inspecionar os recursos Docker necessários.")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        fail("Docker retornou metadados em formato inesperado.")


def labels_match(labels, project, run_id):
    return labels.get(PROJECT_LABEL) == project and labels.get(RUN_LABEL) == run_id


def project_image_refs(project):
    return [f"{project}-{service}:latest" for service in ("db", "app", "test-runner")]


def assert_local_context():
    overrides = ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH")
    if any(os.environ.get(name) for name in overrides):
        fail("remova overrides Docker do ambiente; o runner exige o contexto local selecionado.")
    result = subprocess.run(
        ["docker", "context", "show"], check=True, capture_output=True, text=True
    )
    context_name = result.stdout.strip()
    if not context_name:
        fail("não foi possível identificar o contexto Docker atual.")
    context = docker_json("context", "inspect", context_name)
    endpoint = context[0].get("Endpoints", {}).get("docker", {}).get("Host", "")
    if not endpoint.startswith("unix://"):
        fail("o contexto Docker atual não aponta para um socket local Unix; nenhum daemon remoto será usado.")
    return context_name


def assert_environment(service, expected):
    environment = service.get("environment") or {}
    for key, value in expected.items():
        if str(environment.get(key, "")) != value:
            fail(f"variável {key} divergente no serviço {service.get('name', '?')}.")


def static(config_path, project, run_id):
    try:
        config = json.loads(Path(config_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        fail("não foi possível ler a configuração Compose renderizada.")

    services = config.get("services", {})
    if set(services) != ALLOWED_SERVICES:
        fail("a configuração deve conter somente db, app e test-runner.")
    for name, service in services.items():
        if service.get("container_name") or service.get("env_file"):
            fail(f"container_name ou env_file não permitido no serviço {name}.")
        if service.get("ports"):
            fail(f"portas do host não são permitidas no serviço {name}.")
        if service.get("privileged") or service.get("network_mode"):
            fail(f"modo privilegiado ou rede externa não permitido no serviço {name}.")
        if service.get("volumes") and name != "db":
            fail(f"volumes do host não são permitidos no serviço {name}.")
        if set(service.get("networks", {})) != {"approval_test_network"}:
            fail(f"o serviço {name} precisa usar somente a rede privada do teste.")

    db_build = services["db"].get("build") or {}
    expected_db_context = Path(__file__).resolve().parent / "Databases"
    if (
        Path(db_build.get("context", "")).resolve() != expected_db_context
        or db_build.get("dockerfile") != "Dockerfile.test-mariadb"
    ):
        fail("a imagem MariaDB precisa ser construída do Dockerfile isolado de teste.")
    dockerfile = (expected_db_context / "Dockerfile.test-mariadb").read_text(encoding="utf-8")
    if "FROM mariadb:11.4" not in dockerfile or "MariaDB_MauTratos.sql" not in dockerfile:
        fail("a imagem do banco não fixa MariaDB 11.4 e o schema versionado esperado.")
    db_ignore = (expected_db_context / "Dockerfile.test-mariadb.dockerignore").read_text(encoding="utf-8").splitlines()
    app_ignore = (Path(__file__).resolve().parent / "Dockerfile.test.dockerignore").read_text(encoding="utf-8").splitlines()
    required_env_patterns = {".env", ".env.*", "*.env", "**/.env", "**/.env.*", "**/*.env"}
    if not required_env_patterns.issubset(db_ignore) or not required_env_patterns.issubset(app_ignore):
        fail("os contextos de build não excluem variantes de arquivos .env.")
    for name in ("app", "test-runner"):
        build = services[name].get("build") or {}
        if Path(build.get("context", "")).resolve() != Path(__file__).resolve().parent:
            fail(f"contexto de build inesperado no serviço {name}.")
        if build.get("dockerfile") != "Dockerfile.test":
            fail(f"Dockerfile de teste ausente no serviço {name}.")

    expected_app = {
        "APP_ENV": "testing",
        "DATABASE_HOST": "db",
        "DATABASE_PORT": "3306",
        "DATABASE_USER": "tcc_test",
        "DATABASE_PASSWORD": "tcc_test_only",
        "DATABASE_NAME": "MausTratosDB",
        "BASE_URL": "http://app:8080",
        "CACHE_ENABLED": "false",
    }
    assert_environment(services["app"], expected_app)
    assert_environment(services["test-runner"], expected_app)
    assert_environment(services["test-runner"], {
        "TEST_RUN_ID": run_id,
        "TEST_DATABASE_ADMIN_URL": "mysql+pymysql://root:tcc_test_root_only@db:3306",
    })
    if (
        (services["db"].get("environment") or {}).get("MARIADB_ROOT_PASSWORD") != "tcc_test_root_only"
        or (services["db"].get("environment") or {}).get("MARIADB_ROOT_HOST") != "%"
    ):
        fail("a senha administrativa do banco não é a credencial fictícia da suíte.")

    for name in ALLOWED_SERVICES:
        labels = services[name].get("labels") or {}
        if labels.get(RUN_LABEL) != run_id:
            fail(f"rótulo de execução ausente no serviço {name}.")

    volumes = config.get("volumes", {})
    if set(volumes) != {"approval_test_db"}:
        fail("deve existir somente o volume de banco desta execução.")
    volume = volumes["approval_test_db"]
    if volume.get("external") or volume.get("driver") != "local":
        fail("o volume precisa ser local e descartável, sem origem externa.")
    if volume.get("name") != f"{project}_approval_test_db":
        fail("o volume não pertence ao nome exclusivo desta execução.")
    if (volume.get("labels") or {}).get(RUN_LABEL) != run_id:
        fail("rótulo do volume não corresponde à execução atual.")

    networks = config.get("networks", {})
    if set(networks) != {"approval_test_network"}:
        fail("deve existir somente a rede privada desta execução.")
    network = networks["approval_test_network"]
    if not network.get("internal") or network.get("external"):
        fail("a rede precisa ser privada e não externa.")
    if network.get("name") != f"{project}_network":
        fail("a rede não pertence ao nome exclusivo desta execução.")
    if (network.get("labels") or {}).get(RUN_LABEL) != run_id:
        fail("rótulo da rede não corresponde à execução atual.")

    expected_data_mount = {
        "type": "volume", "source": "approval_test_db", "target": "/var/lib/mysql"
    }
    db_mounts = services["db"].get("volumes", [])
    if len(db_mounts) != 1 or not any(
        mount.get("type") == expected_data_mount["type"]
        and mount.get("source") == expected_data_mount["source"]
        and mount.get("target") == expected_data_mount["target"]
        for mount in db_mounts
    ):
        fail("o banco deve usar somente o volume de dados descartável desta execução.")

    print(f"Preflight estático OK: {project} (execução {run_id}).")


def resources(project):
    container_ids = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label={PROJECT_LABEL}={project}"],
        check=True, capture_output=True, text=True,
    ).stdout.split()
    volume_names = subprocess.run(
        ["docker", "volume", "ls", "-q", "--filter", f"label={PROJECT_LABEL}={project}"],
        check=True, capture_output=True, text=True,
    ).stdout.split()
    network_names = subprocess.run(
        ["docker", "network", "ls", "-q", "--filter", f"label={PROJECT_LABEL}={project}"],
        check=True, capture_output=True, text=True,
    ).stdout.split()
    containers = docker_json("inspect", *container_ids) if container_ids else []
    volumes = docker_json("volume", "inspect", *volume_names) if volume_names else []
    networks = docker_json("network", "inspect", *network_names) if network_names else []
    images = []
    for reference in project_image_refs(project):
        result = subprocess.run(
            ["docker", "image", "inspect", reference],
            check=False, capture_output=True, text=True,
        )
        if result.returncode == 0:
            try:
                images.append((reference, json.loads(result.stdout)[0]))
            except (json.JSONDecodeError, IndexError):
                fail("Docker retornou metadados de imagem em formato inesperado.")
        elif "no such image" not in result.stderr.lower():
            fail("não foi possível conferir uma imagem local do projeto temporário.")
    return containers, volumes, networks, images


def assert_owned(containers, volumes, networks, images, project, run_id):
    problems = []
    for item in containers:
        labels = item.get("Config", {}).get("Labels") or {}
        service = labels.get("com.docker.compose.service")
        if not labels_match(labels, project, run_id) or service not in ALLOWED_SERVICES:
            problems.append(f"container {item.get('Id', '?')[:12]}")
    for item in volumes:
        labels = item.get("Labels") or {}
        if (
            item.get("Name") != f"{project}_approval_test_db"
            or item.get("Driver") != "local"
            or not labels_match(labels, project, run_id)
        ):
            problems.append(f"volume {item.get('Name', '?')}")
    for item in networks:
        labels = item.get("Labels") or {}
        if (
            item.get("Name") != f"{project}_network"
            or not labels_match(labels, project, run_id)
        ):
            problems.append(f"rede {item.get('Name', '?')}")
    for reference, item in images:
        if reference not in (item.get("RepoTags") or []):
            problems.append(f"imagem {reference}")
    if problems:
        fail("propriedade não comprovada; recursos preservados: " + ", ".join(problems))


def assert_absent(project, run_id):
    containers, volumes, networks, images = resources(project)
    if containers or volumes or networks or images:
        assert_owned(containers, volumes, networks, images, project, run_id)
        found = (
            [f"container {item.get('Id', '?')[:12]}" for item in containers]
            + [f"volume {item.get('Name', '?')}" for item in volumes]
            + [f"rede {item.get('Name', '?')}" for item in networks]
            + [f"imagem {reference}" for reference, _item in images]
        )
        fail("o identificador aleatório já possui recursos; todos foram preservados: " + ", ".join(found))
    print("Preflight de colisão OK: nenhum recurso preexistente para este projeto.")


def live(project, run_id, db_id, app_id):
    containers = docker_json("inspect", db_id, app_id)
    by_service = {}
    for item in containers:
        labels = item.get("Config", {}).get("Labels") or {}
        service = labels.get("com.docker.compose.service")
        if not labels_match(labels, project, run_id) or service not in {"db", "app"}:
            fail("um container não pertence ao projeto temporário esperado.")
        if not item.get("State", {}).get("Running"):
            fail(f"container {service} não está ativo.")
        if service == "db" and item.get("State", {}).get("Health", {}).get("Status") != "healthy":
            fail("o banco não passou no healthcheck.")
        if service == "app" and item.get("State", {}).get("Health", {}).get("Status") != "healthy":
            fail("a aplicação de teste não passou no healthcheck.")
        by_service[service] = item

    if set(by_service) != {"db", "app"}:
        fail("containers de banco ou aplicação ausentes/duplicados.")

    expected_network = f"{project}_network"
    network = docker_json("network", "inspect", expected_network)[0]
    if not network.get("Internal") or not labels_match(network.get("Labels") or {}, project, run_id):
        fail("a rede criada não é interna ou não pertence a esta execução.")
    network_members = set((network.get("Containers") or {}).keys())
    if network_members != {item["Id"] for item in containers}:
        fail("a rede privada contém containers fora do par db/app esperado.")

    expected_volume = f"{project}_approval_test_db"
    volume = docker_json("volume", "inspect", expected_volume)[0]
    if volume.get("Driver") != "local" or not labels_match(volume.get("Labels") or {}, project, run_id):
        fail("o volume do banco não pertence a esta execução.")

    db = by_service["db"]
    app = by_service["app"]
    db_env = dict(entry.split("=", 1) for entry in db["Config"].get("Env", []) if "=" in entry)
    app_env = dict(entry.split("=", 1) for entry in app["Config"].get("Env", []) if "=" in entry)
    if (
        db_env.get("MARIADB_DATABASE") != "MausTratosDB"
        or db_env.get("MARIADB_USER") != "tcc_test"
        or db_env.get("MARIADB_ROOT_PASSWORD") != "tcc_test_root_only"
        or db_env.get("MARIADB_ROOT_HOST") != "%"
    ):
        fail("credenciais/configuração do banco não correspondem ao perfil fictício de teste.")
    expected_app_env = {
        "APP_ENV": "testing", "DATABASE_HOST": "db", "DATABASE_PORT": "3306",
        "DATABASE_USER": "tcc_test", "DATABASE_PASSWORD": "tcc_test_only",
        "DATABASE_NAME": "MausTratosDB", "BASE_URL": "http://app:8080",
    }
    if any(app_env.get(key) != value for key, value in expected_app_env.items()):
        fail("variáveis efetivas da aplicação não correspondem ao banco e URL de teste.")

    db_mounts = db.get("Mounts", [])
    data_mount = [mount for mount in db_mounts if mount.get("Destination") == "/var/lib/mysql"]
    if len(data_mount) != 1 or data_mount[0].get("Type") != "volume" or data_mount[0].get("Name") != expected_volume:
        fail("o diretório de dados não usa o volume isolado desta execução.")
    if len(db_mounts) != 1:
        fail("o container de banco possui mounts fora do volume de teste.")
    if app.get("Mounts"):
        fail("a aplicação não deve montar diretórios/volumes do host.")

    for item in containers:
        bindings = item.get("NetworkSettings", {}).get("Ports", {})
        if any(value for value in bindings.values()):
            fail("um container publicou uma porta no host.")

    print(f"Preflight Docker OK: projeto {project}; banco e volume exclusivos; rede interna sem portas publicadas.")


def verify_cleanable(project, run_id):
    containers, volumes, networks, images = resources(project)
    assert_owned(containers, volumes, networks, images, project, run_id)
    print(f"Propriedade de limpeza confirmada para {project}.")


def remove_images(project, run_id):
    containers, volumes, networks, images = resources(project)
    assert_owned(containers, volumes, networks, images, project, run_id)
    if containers or volumes or networks:
        fail("containers, volumes ou rede ainda existem; imagens temporárias foram preservadas.")
    for reference, _item in images:
        result = subprocess.run(
            ["docker", "image", "rm", reference], check=False, capture_output=True, text=True
        )
        if result.returncode:
            fail(f"não foi possível remover a imagem temporária {reference}; ela foi preservada.")
    print(f"Imagens temporárias removidas para {project}.")


def main(argv):
    if len(argv) < 2:
        fail("modo de execução ausente.")
    mode = argv[1]
    try:
        if mode == "static" and len(argv) == 5:
            static(argv[2], argv[3], argv[4])
        elif mode == "assert-local" and len(argv) == 2:
            print(assert_local_context())
        elif mode == "assert-absent" and len(argv) == 4:
            assert_absent(argv[2], argv[3])
        elif mode == "live" and len(argv) == 6:
            live(argv[2], argv[3], argv[4], argv[5])
        elif mode == "verify-cleanable" and len(argv) == 4:
            verify_cleanable(argv[2], argv[3])
        elif mode == "remove-images" and len(argv) == 4:
            remove_images(argv[2], argv[3])
        else:
            fail("argumentos inválidos para o modo solicitado.")
    except subprocess.CalledProcessError:
        fail("a consulta de metadados Docker foi recusada ou falhou.")


if __name__ == "__main__":
    main(sys.argv)
