from sqlalchemy import (
    Date,
    DateTime,
    Integer,
    LargeBinary,
    String,
    Text,
    delete,
    func,
    select,
    update,
)
from sqlalchemy.orm import Mapped, mapped_column

from config.config import get_db
from models.base import Base


class AnimalPerdido(Base):
    __tablename__ = "animais_perdidos"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    nome: Mapped[str] = mapped_column(String(120), nullable=False)
    especie: Mapped[str] = mapped_column(String(40), nullable=False)
    sexo: Mapped[str] = mapped_column(String(30), nullable=False, default="Não informado")
    descricao: Mapped[str] = mapped_column(Text, nullable=False)
    local: Mapped[str] = mapped_column(String(255), nullable=False)
    data_ocorrido: Mapped[Date] = mapped_column(Date, nullable=False)
    contato: Mapped[str] = mapped_column(String(180), nullable=False)

    # A foto fica armazenada no próprio banco, como já acontece com as
    # imagens das notícias do projeto.
    imagem_blob: Mapped[bytes | None] = mapped_column(
        LargeBinary(length=4294967295),
        nullable=True
    )
    imagem_mime: Mapped[str | None] = mapped_column(String(100), nullable=True)

    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="Perdido"
    )
    status_aprovacao: Mapped[str] = mapped_column(
        String(20), nullable=False, default="Pendente", server_default="Pendente"
    )
    autor: Mapped[str] = mapped_column(
        String(150), nullable=False, default="Visitante"
    )
    usuario_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    criado_em: Mapped[DateTime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )


class AnimalPerdidoNegado(Base):
    """Tombstone sem dados pessoais para reconhecer uma decisão de negação."""

    __tablename__ = "animais_perdidos_negados"

    animal_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)


def _to_dict(row, current_user_id=None):
    result = {
        "id": row.id,
        "nome": row.nome,
        "especie": row.especie,
        "sexo": row.sexo,
        "descricao": row.descricao,
        "local": row.local,
        "data_ocorrido": row.data_ocorrido.isoformat() if row.data_ocorrido else "",
        "contato": row.contato,
        "tem_imagem": bool(row.imagem_blob),
        "status": row.status,
        "status_aprovacao": row.status_aprovacao,
        "autor": row.autor,
        "criado_em": row.criado_em.isoformat() if row.criado_em else "",
    }
    if current_user_id is not None:
        result["pode_marcar_encontrado"] = (
            row.status == "Perdido" and row.usuario_id == str(current_user_id)
        )
    return result


def listar_animais(limit=None, current_user_id=None, status=None,
                   status_aprovacao="Aprovado"):
    db = next(get_db())
    try:
        stmt = select(AnimalPerdido)
        if status:
            stmt = stmt.where(AnimalPerdido.status == status)
        if status_aprovacao is not None:
            stmt = stmt.where(AnimalPerdido.status_aprovacao == status_aprovacao)
        stmt = stmt.order_by(AnimalPerdido.criado_em.desc())
        if limit:
            stmt = stmt.limit(limit)
        rows = db.scalars(stmt).all()
        return [_to_dict(row, current_user_id) for row in rows]
    finally:
        db.close()


def buscar_animal(animal_id):
    db = next(get_db())
    try:
        row = db.get(AnimalPerdido, animal_id)
        return _to_dict(row) if row else None
    finally:
        db.close()


def obter_imagem_animal(animal_id, permitir_pendente=False):
    db = next(get_db())
    try:
        row = db.get(AnimalPerdido, animal_id)
        if (not row or not row.imagem_blob
                or (not permitir_pendente and row.status_aprovacao != "Aprovado")):
            return None
        return row.imagem_blob, (row.imagem_mime or "image/jpeg")
    finally:
        db.close()


def cadastrar_animal(dados, imagem_blob=None, imagem_mime=None):
    db = next(get_db())
    try:
        row = AnimalPerdido(
            **dados,
            status_aprovacao="Pendente",
            imagem_blob=imagem_blob,
            imagem_mime=imagem_mime
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return _to_dict(row)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def atualizar_animal(animal_id, dados, imagem_blob=None, imagem_mime=None,
                     alterar_imagem=False, remover_imagem=False):
    db = next(get_db())
    try:
        row = db.get(AnimalPerdido, animal_id)
        if not row:
            return None

        for key, value in dados.items():
            setattr(row, key, value)

        if remover_imagem:
            row.imagem_blob = None
            row.imagem_mime = None
        elif alterar_imagem:
            row.imagem_blob = imagem_blob
            row.imagem_mime = imagem_mime

        db.commit()
        db.refresh(row)
        return _to_dict(row)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def excluir_animal(animal_id):
    db = next(get_db())
    try:
        row = db.get(AnimalPerdido, animal_id)
        if not row:
            return False
        db.delete(row)
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def marcar_animal_encontrado(animal_id, usuario_id):
    """Atualiza o status somente quando a postagem pertence a quem solicitou."""
    db = next(get_db())
    try:
        result = db.execute(
            update(AnimalPerdido)
            .where(
                AnimalPerdido.id == animal_id,
                AnimalPerdido.usuario_id == str(usuario_id),
                AnimalPerdido.status == "Perdido",
                AnimalPerdido.status_aprovacao == "Aprovado",
            )
            .values(status="Encontrado")
        )
        if result.rowcount:
            db.commit()
            row = db.get(AnimalPerdido, animal_id)
            return "updated", _to_dict(row)

        db.rollback()
        row = db.get(AnimalPerdido, animal_id)
        if not row:
            return "not_found", None
        if row.usuario_id != str(usuario_id):
            return "forbidden", None
        if row.status == "Encontrado":
            return "already_found", _to_dict(row)
        if row.status_aprovacao != "Aprovado":
            return "not_published", None
        return "not_found", None
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def decidir_aprovacao_animal(animal_id, decisao):
    """Aplica uma única decisão condicional e registra tombstone de negação."""
    if decisao not in ("Aprovado", "Negado"):
        raise ValueError("Decisão de aprovação inválida.")

    db = next(get_db())
    try:
        if decisao == "Aprovado":
            result = db.execute(
                update(AnimalPerdido)
                .where(
                    AnimalPerdido.id == animal_id,
                    AnimalPerdido.status_aprovacao == "Pendente",
                )
                .values(status_aprovacao="Aprovado")
                .execution_options(synchronize_session=False)
            )
            if result.rowcount == 1:
                db.commit()
                row = db.get(AnimalPerdido, animal_id)
                return "approved", _to_dict(row)
        else:
            result = db.execute(
                delete(AnimalPerdido).where(
                    AnimalPerdido.id == animal_id,
                    AnimalPerdido.status_aprovacao == "Pendente",
                )
            )
            if result.rowcount == 1:
                db.add(AnimalPerdidoNegado(animal_id=animal_id))
                db.commit()
                return "rejected", {"id": animal_id, "status_aprovacao": "Negado"}

        # A zero rowcount may mean an earlier decision won or the ID never
        # existed. The tombstone distinguishes a previous rejection from 404.
        db.rollback()
        row = db.get(AnimalPerdido, animal_id)
        if row:
            return "already_decided", _to_dict(row)
        if db.get(AnimalPerdidoNegado, animal_id):
            return "already_decided", {"id": animal_id, "status_aprovacao": "Negado"}
        return "not_found", None
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
