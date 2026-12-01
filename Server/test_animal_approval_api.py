"""Focused Flask API checks for moderation authorization and SQL redaction."""

import os

from unittest.mock import patch

import pytest
from sqlalchemy.exc import SQLAlchemyError

if os.getenv("APP_ENV") != "testing" or os.getenv("TEST_ISOLATION_PREFLIGHT") != "passed":
    raise RuntimeError("Os testes de aprovação exigem o runner isolado após seu preflight.")

from main import app


@pytest.fixture
def client():
    app.config.update(TESTING=True)
    with app.test_client() as test_client:
        yield test_client


def set_role(client, role):
    with client.session_transaction() as session:
        session["role"] = role
        session["usuario_id"] = "17" if role == "user" else "1" if role == "admin" else None
        session["usuario_nome"] = "Test"


def test_queue_and_decision_require_admin_and_never_cache_private_responses(client):
    anonymous_queue = client.get("/api/admin/animais-perdidos")
    anonymous_decision = client.patch(
        "/api/admin/animais-perdidos/1/aprovacao", json={"decisao": "Aprovado"}
    )
    assert anonymous_queue.status_code == 403
    assert anonymous_decision.status_code == 403
    assert anonymous_queue.headers["Cache-Control"] == "private, no-store"
    assert anonymous_decision.headers["Cache-Control"] == "private, no-store"

    set_role(client, "user")
    user_queue = client.get("/api/admin/animais-perdidos")
    user_decision = client.patch(
        "/api/admin/animais-perdidos/1/aprovacao", json={"decisao": "Aprovado"}
    )
    assert user_queue.status_code == 403
    assert user_decision.status_code == 403
    assert user_queue.headers["Cache-Control"] == "private, no-store"
    assert user_decision.headers["Cache-Control"] == "private, no-store"

    set_role(client, "admin")
    with patch("controllers.animais_perdidos.listar_animais", return_value=[]):
        admin_queue = client.get("/api/admin/animais-perdidos")
    assert admin_queue.status_code == 200
    assert admin_queue.headers["Cache-Control"] == "private, no-store"


def test_edicao_exclusao_e_imagem_admin_sao_private_no_store(client):
    set_role(client, "admin")
    payload = {
        "nome": "Animal de teste",
        "especie": "Gato",
        "descricao": "Cadastro de teste.",
        "local": "Local de teste",
        "data_ocorrido": "2026-10-17",
        "contato": "teste@example.invalid",
        "status": "Perdido",
    }
    with (
        patch("controllers.animais_perdidos.buscar_animal", return_value={"id": 22, "autor": "test"}),
        patch("controllers.animais_perdidos.atualizar_animal", return_value={"id": 22}),
    ):
        updated = client.put("/api/animais-perdidos/22", data=payload)
    assert updated.status_code == 200
    assert updated.headers["Cache-Control"] == "private, no-store"

    with patch("controllers.animais_perdidos.excluir_animal", return_value=True):
        deleted = client.delete("/api/animais-perdidos/22")
    assert deleted.status_code == 204
    assert deleted.headers["Cache-Control"] == "private, no-store"

    with patch(
        "controllers.animais_perdidos.obter_imagem_animal",
        return_value=(b"png-test", "image/png"),
    ):
        image = client.get("/api/animais-perdidos/22/imagem")
    assert image.status_code == 200
    assert image.headers["Cache-Control"] == "private, no-store"


@pytest.mark.parametrize("endpoint,method", [
    ("/api/animais-perdidos", "get"),
    ("/api/admin/animais-perdidos", "get"),
])
def test_sqlalchemy_error_is_logged_but_not_returned_to_client(client, caplog, endpoint, method):
    secret = "SECRET_SQL_FROM_TEST_DRIVER_6f19"
    set_role(client, "admin") if "/admin/" in endpoint else None
    with patch(
        "controllers.animais_perdidos.listar_animais",
        side_effect=SQLAlchemyError(secret),
    ):
        response = getattr(client, method)(endpoint)

    body = response.get_json()
    assert response.status_code == 500
    assert body["code"] == "DB_ERROR"
    assert "details" not in body
    assert secret not in response.get_data(as_text=True)
    assert secret in caplog.text
    if "/admin/" in endpoint:
        assert response.headers["Cache-Control"] == "private, no-store"


def test_decision_sqlalchemy_error_is_redacted_and_not_cached(client, caplog):
    set_role(client, "admin")
    secret = "SECRET_APPROVAL_SQL_DRIVER_92ac"
    with patch(
        "controllers.animais_perdidos.decidir_aprovacao_animal",
        side_effect=SQLAlchemyError(secret),
    ):
        response = client.patch(
            "/api/admin/animais-perdidos/1/aprovacao", json={"decisao": "Negado"}
        )

    body = response.get_json()
    assert response.status_code == 500
    assert body["code"] == "DB_ERROR"
    assert "details" not in body
    assert secret not in response.get_data(as_text=True)
    assert secret in caplog.text
    assert response.headers["Cache-Control"] == "private, no-store"


def test_decision_model_rolls_back_after_database_error(monkeypatch):
    from models import animais_perdidos

    class BrokenSession:
        rollbacks = 0
        closed = False

        def execute(self, _statement):
            raise SQLAlchemyError("database failure")

        def rollback(self):
            self.rollbacks += 1

        def close(self):
            self.closed = True

    fake = BrokenSession()

    def fake_get_db():
        yield fake

    monkeypatch.setattr(animais_perdidos, "get_db", fake_get_db)
    with pytest.raises(SQLAlchemyError):
        animais_perdidos.decidir_aprovacao_animal(1, "Aprovado")
    assert fake.rollbacks == 1
    assert fake.closed is True



@pytest.mark.parametrize("raw_json", ["{", "[]", '\"texto\"', "null", "42", "true"])
def test_decision_rejects_non_object_json_with_400(client, raw_json):
    set_role(client, "admin")
    with patch("controllers.animais_perdidos.decidir_aprovacao_animal") as decide:
        response = client.patch(
            "/api/admin/animais-perdidos/1/aprovacao",
            data=raw_json,
            content_type="application/json",
        )

    assert response.status_code == 400
    assert response.get_json()["code"] == "VALIDATION_ERROR"
    assert response.headers["Cache-Control"] == "private, no-store"
    decide.assert_not_called()
