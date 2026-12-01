"""In-container database identity check, run before the integration suite."""

import os
import re

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


def require(condition, message):
    if not condition:
        raise SystemExit(f"Preflight recusado: {message}")


run_id = os.getenv("TEST_RUN_ID", "")
project = os.getenv("EXPECTED_COMPOSE_PROJECT", "")
expected_hostname = os.getenv("EXPECTED_DB_HOSTNAME", "")
require(os.getenv("APP_ENV") == "testing", "APP_ENV não é testing.")
require(re.fullmatch(r"[0-9a-f]{32}", run_id) is not None, "identificador da execução inválido.")
require(project == f"tcc-approval-test-{run_id}", "projeto Compose diverge da execução atual.")
require(os.getenv("DATABASE_HOST") == "db", "host do banco não é o serviço isolado.")
require(os.getenv("DATABASE_PORT") == "3306", "porta interna do banco inesperada.")
require(os.getenv("DATABASE_NAME") == "MausTratosDB", "nome do banco de teste inesperado.")
require(os.getenv("DATABASE_USER") == "tcc_test", "usuário do banco não é o usuário fictício de teste.")
require(os.getenv("DATABASE_PASSWORD") == "tcc_test_only", "credencial de teste inesperada.")
require(os.getenv("BASE_URL") == "http://app:8080", "URL de teste não aponta para o serviço Compose esperado.")
require(expected_hostname != "", "hostname do container de banco não foi verificado pelo host.")

admin_url = make_url(os.getenv("TEST_DATABASE_ADMIN_URL", ""))
require(
    admin_url.drivername == "mysql+pymysql"
    and admin_url.username == "root"
    and admin_url.password == "tcc_test_root_only"
    and admin_url.host == "db"
    and admin_url.port == 3306
    and admin_url.database is None,
    "URL administrativa não corresponde ao banco descartável sem schema padrão.",
)

engine = create_engine(
    "mysql+pymysql://tcc_test:tcc_test_only@db:3306/MausTratosDB",
    pool_pre_ping=True,
)
try:
    with engine.connect() as connection:
        database, hostname, version = connection.execute(
            text("SELECT DATABASE(), @@hostname, VERSION()")
        ).one()
    require(database == "MausTratosDB", "conexão chegou a outro schema.")
    require(hostname == expected_hostname, "o servidor conectado não é o container inspecionado.")
    require("MariaDB" in version and "11.4." in version, "a versão do servidor não é MariaDB 11.4.")
finally:
    engine.dispose()

print(
    "Preflight de banco OK: APP_ENV=testing; banco exclusivo MausTratosDB; "
    f"MariaDB {version}; projeto {project}; nenhum endpoint remoto."
)
