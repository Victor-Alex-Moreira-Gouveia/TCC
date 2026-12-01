"""Real MariaDB migration tests using only per-test scratch schemas."""

import os
import re
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

if os.getenv("APP_ENV") != "testing":
    raise RuntimeError("Migrações de teste exigem APP_ENV=testing.")
if os.getenv("TEST_ISOLATION_PREFLIGHT") != "passed":
    raise RuntimeError("Execute os testes de migração somente após o preflight do runner isolado.")

from config import config as app_config
from models import Base
from models.animais_perdidos import AnimalPerdido, AnimalPerdidoNegado


RUN_ID = os.getenv("TEST_RUN_ID", "")
PROJECT = os.getenv("EXPECTED_COMPOSE_PROJECT", "")
ADMIN_URL = make_url(os.getenv("TEST_DATABASE_ADMIN_URL", ""))
if (
    re.fullmatch(r"[0-9a-f]{32}", RUN_ID) is None
    or PROJECT != f"tcc-approval-test-{RUN_ID}"
    or ADMIN_URL.host != "db"
    or ADMIN_URL.database is not None
    or ADMIN_URL.username != "root"
):
    raise RuntimeError("Ambiente da suíte de migrações não passou pela validação de isolamento.")


@pytest.fixture
def scratch_schema(monkeypatch):
    prefix = f"tcc_mig_{RUN_ID[:8]}_"
    schema_name = prefix + uuid.uuid4().hex[:12]
    if not schema_name.startswith(prefix) or len(schema_name) > 64:
        raise RuntimeError("Nome de schema temporário fora do prefixo permitido.")

    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    engine = None
    try:
        with admin_engine.begin() as connection:
            connection.execute(text(
                f"CREATE DATABASE `{schema_name}` CHARACTER SET utf8mb4 "
                "COLLATE utf8mb4_unicode_ci"
            ))
        engine = create_engine(ADMIN_URL.set(database=schema_name), pool_pre_ping=True)
        monkeypatch.setattr(app_config, "engine", engine)
        yield engine
    finally:
        if engine is not None:
            engine.dispose()
        if schema_name.startswith(prefix) and re.fullmatch(r"tcc_mig_[0-9a-f]{8}_[0-9a-f]{12}", schema_name):
            with admin_engine.begin() as connection:
                connection.execute(text(f"DROP DATABASE IF EXISTS `{schema_name}`"))
        admin_engine.dispose()


def create_tables(engine):
    Base.metadata.create_all(bind=engine)
    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO noticias (titulo, corpo) VALUES ('migration-fixture', 'isolated test row')"
        ))


def insert_animal(connection, *, animal_id=901, approval="Pendente"):
    connection.execute(text(
        "INSERT INTO animais_perdidos "
        "(id, nome, especie, sexo, descricao, `local`, data_ocorrido, contato, "
        "status, status_aprovacao, autor) "
        "VALUES (:id, 'fixture', 'Cachorro', 'Não informado', 'fixture', 'Local', "
        "'2026-10-17', 'teste@example.invalid', 'Perdido', :approval, 'migration-test')"
    ), {"id": animal_id, "approval": approval})


def approval_column(engine):
    with engine.connect() as connection:
        return next(
            row for row in connection.execute(text("SHOW COLUMNS FROM animais_perdidos"))
            if row[0] == "status_aprovacao"
        )


def test_banco_novo_cria_coluna_e_tabela_de_tombstones(scratch_schema):
    app_config.init_db_schema(Base)

    column = approval_column(scratch_schema)
    assert str(column[1]).lower() == "varchar(20)"
    assert column[2] == "NO"
    assert column[4] == "Pendente"
    assert AnimalPerdidoNegado.__tablename__ == "animais_perdidos_negados"
    with scratch_schema.connect() as connection:
        assert connection.execute(text(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = DATABASE() AND table_name = 'animais_perdidos_negados'"
        )).scalar_one() == 1


def test_banco_legado_sem_coluna_preserva_registro_como_aprovado(scratch_schema):
    create_tables(scratch_schema)
    with scratch_schema.begin() as connection:
        insert_animal(connection, animal_id=902)
        connection.execute(text("ALTER TABLE animais_perdidos DROP COLUMN status_aprovacao"))

    app_config.init_db_schema(Base)

    with scratch_schema.begin() as connection:
        old_row = connection.execute(text(
            "SELECT status_aprovacao FROM animais_perdidos WHERE id = 902"
        )).scalar_one()
        assert old_row == "Aprovado"
        connection.execute(text(
            "INSERT INTO animais_perdidos "
            "(nome, especie, sexo, descricao, `local`, data_ocorrido, contato, status, autor) "
            "VALUES ('new', 'Gato', 'Não informado', 'new', 'Local', '2026-10-17', "
            "'teste@example.invalid', 'Perdido', 'migration-test')"
        ))
        new_row = connection.execute(text(
            "SELECT status_aprovacao FROM animais_perdidos WHERE nome = 'new'"
        )).scalar_one()
        assert new_row == "Pendente"


def test_inicializacao_repetida_e_idempotente(scratch_schema):
    app_config.init_db_schema(Base)
    with scratch_schema.begin() as connection:
        insert_animal(connection, animal_id=903, approval="Pendente")

    app_config.init_db_schema(Base)

    with scratch_schema.connect() as connection:
        assert connection.execute(text(
            "SELECT status_aprovacao FROM animais_perdidos WHERE id = 903"
        )).scalar_one() == "Pendente"
    assert approval_column(scratch_schema)[4] == "Pendente"


def test_coluna_preexistente_com_default_pendente_e_preservada(scratch_schema):
    create_tables(scratch_schema)
    with scratch_schema.begin() as connection:
        insert_animal(connection, animal_id=904, approval="Pendente")

    app_config.init_db_schema(Base)

    assert approval_column(scratch_schema)[4] == "Pendente"
    with scratch_schema.connect() as connection:
        assert connection.execute(text(
            "SELECT status_aprovacao FROM animais_perdidos WHERE id = 904"
        )).scalar_one() == "Pendente"


def test_default_legado_diferente_muda_sem_regravar_valores(scratch_schema):
    create_tables(scratch_schema)
    with scratch_schema.begin() as connection:
        insert_animal(connection, animal_id=905, approval="Aprovado")
        connection.execute(text(
            "ALTER TABLE animais_perdidos ALTER COLUMN status_aprovacao SET DEFAULT 'Aprovado'"
        ))

    app_config.init_db_schema(Base)

    assert approval_column(scratch_schema)[4] == "Pendente"
    with scratch_schema.connect() as connection:
        assert connection.execute(text(
            "SELECT status_aprovacao FROM animais_perdidos WHERE id = 905"
        )).scalar_one() == "Aprovado"


def test_coluna_incompativel_interrompe_sem_converter_dados(scratch_schema):
    create_tables(scratch_schema)
    with scratch_schema.begin() as connection:
        insert_animal(connection, animal_id=906, approval="Pendente")
        connection.execute(text(
            "ALTER TABLE animais_perdidos MODIFY status_aprovacao "
            "VARCHAR(50) NULL DEFAULT 'incompatível'"
        ))

    with pytest.raises(RuntimeError, match="migração obrigatória de aprovação"):
        app_config.init_db_schema(Base)

    column = approval_column(scratch_schema)
    assert str(column[1]).lower() == "varchar(50)"
    assert column[2] == "YES"
    assert column[4] == "incompatível"
    with scratch_schema.connect() as connection:
        assert connection.execute(text(
            "SELECT status_aprovacao FROM animais_perdidos WHERE id = 906"
        )).scalar_one() == "Pendente"


def test_falha_de_migracao_impede_inicializacao(scratch_schema, monkeypatch, caplog):
    create_tables(scratch_schema)
    secondary_calls = []

    def fail_migration(_connection):
        raise app_config.AnimalApprovalSchemaMigrationError("synthetic migration failure")

    monkeypatch.setattr(app_config, "_ensure_animal_approval_schema", fail_migration)
    monkeypatch.setattr(
        app_config, "ensure_ajuda_schema", lambda: secondary_calls.append("called")
    )
    with pytest.raises(RuntimeError, match="migração obrigatória de aprovação"):
        app_config.init_db_schema(Base)
    assert "inicialização foi interrompida" in caplog.text
    assert any(record.exc_info for record in caplog.records)
    assert secondary_calls == []



def test_falha_nao_relacionada_mantem_aviso_sem_fail_fast(monkeypatch, capsys):
    class BrokenEngine:
        def begin(self):
            raise RuntimeError("unrelated migration failure")

    monkeypatch.setattr(app_config, "engine", BrokenEngine())

    app_config.ensure_ajuda_schema()

    output = capsys.readouterr().out
    assert "Alerta geral de migração: unrelated migration failure" in output



def test_create_all_failure_aborts_schema_initialization_and_logs_traceback(monkeypatch, caplog):
    def fail_create_all(*, bind):
        raise RuntimeError("synthetic create_all failure")

    monkeypatch.setattr(Base.metadata, "create_all", fail_create_all)
    monkeypatch.setattr(app_config, "ensure_ajuda_schema", lambda: None)

    with pytest.raises(RuntimeError, match="preparação do schema ORM") as error:
        app_config.init_db_schema(Base)

    assert isinstance(error.value.__cause__, RuntimeError)
    assert "synthetic create_all failure" in caplog.text
    assert any(record.exc_info for record in caplog.records)


def test_create_all_failure_never_skips_approval_migration_silently(monkeypatch):
    migration_calls = []

    def fail_create_all(*, bind):
        raise RuntimeError("create_all stopped before migration")

    monkeypatch.setattr(Base.metadata, "create_all", fail_create_all)
    monkeypatch.setattr(
        app_config, "ensure_ajuda_schema", lambda: migration_calls.append("called")
    )

    with pytest.raises(RuntimeError, match="preparação do schema ORM"):
        app_config.init_db_schema(Base)

    assert migration_calls == []


def test_inicializacao_executa_create_all_migracao_e_migracoes_secundarias_em_ordem(monkeypatch):
    calls = []
    monkeypatch.setattr(
        Base.metadata, "create_all", lambda *, bind: calls.append("create_all")
    )
    monkeypatch.setattr(
        app_config,
        "_run_animal_approval_schema_migration",
        lambda: calls.append("animal_approval"),
    )
    monkeypatch.setattr(
        app_config, "ensure_ajuda_schema", lambda: calls.append("ensure_ajuda_schema")
    )

    app_config.init_db_schema(Base)

    assert calls == ["create_all", "animal_approval", "ensure_ajuda_schema"]


def test_falha_ao_abrir_transacao_da_migracao_obrigatoria_interrompe_inicializacao(
    monkeypatch, caplog
):
    class BrokenEngine:
        def begin(self):
            raise RuntimeError("approval connection unavailable")

    secondary_calls = []
    monkeypatch.setattr(Base.metadata, "create_all", lambda *, bind: None)
    monkeypatch.setattr(app_config, "engine", BrokenEngine())
    monkeypatch.setattr(
        app_config, "ensure_ajuda_schema", lambda: secondary_calls.append("called")
    )

    with pytest.raises(RuntimeError, match="migração obrigatória de aprovação") as error:
        app_config.init_db_schema(Base)

    assert isinstance(error.value.__cause__, app_config.AnimalApprovalSchemaMigrationError)
    assert "approval connection unavailable" in caplog.text
    assert any(record.exc_info for record in caplog.records)
    assert secondary_calls == []


def test_falha_secundaria_nao_impede_migracao_obrigatoria_ja_executada(
    monkeypatch, capsys
):
    calls = []
    monkeypatch.setattr(Base.metadata, "create_all", lambda *, bind: calls.append("create_all"))
    monkeypatch.setattr(
        app_config,
        "_run_animal_approval_schema_migration",
        lambda: calls.append("animal_approval"),
    )

    def fail_secondary_migrations():
        calls.append("ensure_ajuda_schema")
        raise RuntimeError("unrelated secondary migration failure")

    monkeypatch.setattr(app_config, "ensure_ajuda_schema", fail_secondary_migrations)

    app_config.init_db_schema(Base)

    assert calls == ["create_all", "animal_approval", "ensure_ajuda_schema"]
    assert "unrelated secondary migration failure" in capsys.readouterr().out


def tombstone_schema(engine):
    with engine.connect() as connection:
        table_engine = connection.execute(text(
            "SELECT ENGINE FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA = DATABASE() "
            "AND TABLE_NAME = 'animais_perdidos_negados'"
        )).scalar_one_or_none()
        column = connection.execute(text(
            "SELECT DATA_TYPE, COLUMN_TYPE, IS_NULLABLE, COLUMN_KEY "
            "FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() "
            "AND TABLE_NAME = 'animais_perdidos_negados' "
            "AND COLUMN_NAME = 'animal_id'"
        )).one_or_none()
        primary_columns = connection.execute(text(
            "SELECT COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE "
            "WHERE TABLE_SCHEMA = DATABASE() "
            "AND TABLE_NAME = 'animais_perdidos_negados' "
            "AND CONSTRAINT_NAME = 'PRIMARY' ORDER BY ORDINAL_POSITION"
        )).scalars().all()
    return table_engine, column, primary_columns


def test_tabela_auxiliar_ausente_e_criada_e_validada(scratch_schema, monkeypatch):
    create_tables(scratch_schema)
    with scratch_schema.begin() as connection:
        connection.execute(text("DROP TABLE animais_perdidos_negados"))
    monkeypatch.setattr(Base.metadata, "create_all", lambda *, bind: None)

    app_config.init_db_schema(Base)

    table_engine, column, primary_columns = tombstone_schema(scratch_schema)
    assert str(table_engine).lower() == "innodb"
    assert column is not None
    assert str(column[0]).lower() in ("int", "integer")
    assert "unsigned" not in str(column[1]).lower()
    assert column[2] == "NO"
    assert column[3] == "PRI"
    assert primary_columns == ["animal_id"]


def test_tabela_auxiliar_preexistente_compativel_e_aceita(scratch_schema):
    create_tables(scratch_schema)

    app_config.init_db_schema(Base)

    table_engine, column, primary_columns = tombstone_schema(scratch_schema)
    assert str(table_engine).lower() == "innodb"
    assert column is not None
    assert str(column[0]).lower() in ("int", "integer")
    assert "unsigned" not in str(column[1]).lower()
    assert column[2] == "NO"
    assert column[3] == "PRI"
    assert primary_columns == ["animal_id"]


@pytest.mark.parametrize(
    "column_definition, table_engine, error_fragment, expected_data_type, expected_nullable, expected_primary",
    [
        ("animal_id VARCHAR(30) NOT NULL PRIMARY KEY", "InnoDB", "INT assinado", "varchar", "NO", ["animal_id"]),
        ("animal_id INT UNSIGNED NOT NULL PRIMARY KEY", "InnoDB", "INT assinado", "int", "NO", ["animal_id"]),
        ("animal_id INT NULL", "InnoDB", "NOT NULL", "int", "YES", []),
        ("animal_id INT NOT NULL", "InnoDB", "chave primária", "int", "NO", []),
        ("animal_id INT NOT NULL PRIMARY KEY", "MyISAM", "InnoDB", "int", "NO", ["animal_id"]),
        ("other_id INT NOT NULL PRIMARY KEY", "InnoDB", "não contém a coluna", None, None, ["other_id"]),
    ],
)
def test_tabela_auxiliar_incompativel_falha_sem_ser_recriada(
    scratch_schema, column_definition, table_engine, error_fragment,
    expected_data_type, expected_nullable, expected_primary
):
    create_tables(scratch_schema)
    with scratch_schema.begin() as connection:
        connection.execute(text("DROP TABLE animais_perdidos_negados"))
        connection.execute(text(
            f"CREATE TABLE animais_perdidos_negados ({column_definition}) "
            f"ENGINE={table_engine}"
        ))

    with scratch_schema.begin() as connection:
        with pytest.raises(
            app_config.AnimalApprovalSchemaMigrationError, match=error_fragment
        ):
            app_config._ensure_animal_approval_schema(connection)

    preserved_engine, preserved_column, preserved_primary = tombstone_schema(scratch_schema)
    assert str(preserved_engine).lower() == table_engine.lower()
    if expected_data_type is None:
        assert preserved_column is None
    else:
        assert preserved_column is not None
        assert str(preserved_column[0]).lower() == expected_data_type
        assert preserved_column[2] == expected_nullable
    assert preserved_primary == expected_primary
