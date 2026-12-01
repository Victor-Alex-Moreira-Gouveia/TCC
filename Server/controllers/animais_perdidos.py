from datetime import date
from sqlalchemy.exc import SQLAlchemyError

from flask import Blueprint, current_app, request, session, send_file
from io import BytesIO

from models.animais_perdidos import (
    cadastrar_animal,
    listar_animais,
    buscar_animal,
    obter_imagem_animal,
    atualizar_animal,
    excluir_animal,
    marcar_animal_encontrado,
    decidir_aprovacao_animal,
)
from utils import success_response, error_response


animais_perdidos_bp = Blueprint(
    "animais_perdidos",
    __name__,
    url_prefix="/api"
)

ALLOWED_IMAGE_TYPES = {
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/gif",
}

MAX_IMAGE_SIZE = 5 * 1024 * 1024


def _ler_imagem(upload):
    if not upload or not upload.filename:
        return None, None, None

    if upload.mimetype not in ALLOWED_IMAGE_TYPES:
        return None, None, "Envie uma imagem JPG, PNG, WEBP ou GIF."

    conteudo = upload.read(MAX_IMAGE_SIZE + 1)
    if len(conteudo) > MAX_IMAGE_SIZE:
        return None, None, "A imagem deve ter no máximo 5 MB."

    return conteudo, upload.mimetype, None


def _validar_campos(data):
    valores = {
        "nome": (data.get("nome") or "").strip(),
        "especie": (data.get("especie") or "").strip(),
        "sexo": (data.get("sexo") or "Não informado").strip(),
        "descricao": (data.get("descricao") or "").strip(),
        "local": (data.get("local") or "").strip(),
        "data_ocorrido": (data.get("data_ocorrido") or "").strip(),
        "contato": (data.get("contato") or "").strip(),
        "status": (data.get("status") or "Perdido").strip(),
    }

    erros = {}

    obrigatorios = (
        "nome",
        "especie",
        "descricao",
        "local",
        "data_ocorrido",
        "contato",
    )
    for campo in obrigatorios:
        if not valores[campo]:
            erros[campo] = "Campo obrigatório."

    if valores["nome"] and len(valores["nome"]) > 120:
        erros["nome"] = "Use no máximo 120 caracteres."

    if valores["local"] and len(valores["local"]) > 255:
        erros["local"] = "Use no máximo 255 caracteres."

    if valores["contato"] and len(valores["contato"]) > 180:
        erros["contato"] = "Use no máximo 180 caracteres."

    if valores["status"] not in ("Perdido", "Encontrado"):
        erros["status"] = "Situação inválida."

    if valores["data_ocorrido"]:
        try:
            valores["data_ocorrido"] = date.fromisoformat(
                valores["data_ocorrido"]
            )
        except ValueError:
            erros["data_ocorrido"] = "Informe uma data válida."

    return valores, erros


def _admin_only():
    return session.get("role") == "admin"


def _private_no_store(response):
    response = current_app.make_response(response)
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _database_error(log_message, public_message):
    current_app.logger.exception(log_message)
    return error_response(public_message, "DB_ERROR", status=500)


@animais_perdidos_bp.route("/animais-perdidos", methods=["GET"])
def get_animais_perdidos():
    try:
        limite = request.args.get("limit", type=int)
        if limite is not None:
            limite = max(1, min(limite, 50))
        current_user_id = (
            session.get("usuario_id")
            if session.get("role") in ("admin", "user") else None
        )
        rows = listar_animais(limite, current_user_id, status_aprovacao="Aprovado")
        return success_response(rows)
    except SQLAlchemyError:
        return _database_error("Falha ao carregar a listagem pública de animais.",
                               "Não foi possível carregar os animais.")


@animais_perdidos_bp.route("/preview/animais-encontrados", methods=["GET"])
def get_animais_encontrados_preview():
    try:
        rows = listar_animais(limit=3, status="Encontrado")
        preview = []
        for row in rows:
            descricao = (row.get("descricao") or "").strip()
            resumo = descricao[:140].rstrip()
            if len(descricao) > 140:
                resumo += "…"
            preview.append({
                "id": row["id"],
                "nome": row.get("nome") or "Animal encontrado",
                "especie": row.get("especie") or "Espécie não informada",
                "local": row.get("local") or "Local não informado",
                "data_ocorrido": row.get("data_ocorrido"),
                "resumo": resumo,
                "imagem_url": (
                    f"/api/animais-perdidos/{row['id']}/imagem"
                    if row.get("tem_imagem") else None
                ),
            })
        return success_response(preview)
    except SQLAlchemyError:
        return _database_error("Falha ao carregar o preview de animais encontrados.",
                               "Não foi possível carregar os animais encontrados.")


@animais_perdidos_bp.route("/admin/animais-perdidos", methods=["GET"])
def get_animais_perdidos_admin():
    if not _admin_only():
        return _private_no_store(error_response("Acesso não autorizado.", "UNAUTHORIZED", status=403))
    try:
        rows = listar_animais(status_aprovacao=None)
        return _private_no_store(success_response(rows))
    except SQLAlchemyError:
        return _private_no_store(_database_error(
            "Falha ao carregar a fila administrativa de animais.",
            "Não foi possível carregar os animais."
        ))


@animais_perdidos_bp.route(
    "/admin/animais-perdidos/<int:animal_id>/aprovacao", methods=["PATCH"]
)
def patch_aprovacao_animal(animal_id):
    if not _admin_only():
        return _private_no_store(error_response("Acesso não autorizado.", "UNAUTHORIZED", status=403))
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _private_no_store(error_response(
            "Envie um objeto JSON com a decisão.", "VALIDATION_ERROR", status=400
        ))
    decisao = payload.get("decisao")
    if decisao not in ("Aprovado", "Negado"):
        return _private_no_store(error_response(
            "Escolha aprovar ou negar a solicitação.", "VALIDATION_ERROR", status=400
        ))
    try:
        resultado, animal = decidir_aprovacao_animal(animal_id, decisao)
        if resultado == "approved":
            return _private_no_store(success_response(animal, "Solicitação aprovada e publicada."))
        if resultado == "rejected":
            return _private_no_store(success_response(animal, "Solicitação negada e excluída."))
        if resultado == "already_decided":
            return _private_no_store(error_response(
                "Esta solicitação já foi decidida.", "ALREADY_DECIDED", status=409
            ))
        return _private_no_store(error_response("Animal não encontrado.", "NOT_FOUND", status=404))
    except SQLAlchemyError:
        return _private_no_store(_database_error(
            "Falha ao decidir a solicitação de animal.",
            "Não foi possível decidir a solicitação."
        ))


@animais_perdidos_bp.route("/animais-perdidos", methods=["POST"])
def post_animal_perdido():
    if session.get("role") not in ("admin", "user") or session.get("usuario_id") is None:
        return error_response("Entre na sua conta para publicar um animal.", "UNAUTHORIZED", status=401)

    dados, erros = _validar_campos(request.form)

    imagem_blob, imagem_mime, erro_imagem = _ler_imagem(
        request.files.get("imagem")
    )
    if erro_imagem:
        erros["imagem"] = erro_imagem

    dados["autor"] = str(
        session.get("usuario_nome")
        or session.get("usuario_id")
        or "Visitante"
    )
    dados["usuario_id"] = str(session.get("usuario_id"))

    if erros:
        return error_response(
            "Verifique os campos do cadastro.",
            "VALIDATION_ERROR",
            erros,
            400
        )

    try:
        animal = cadastrar_animal(
            dados,
            imagem_blob=imagem_blob,
            imagem_mime=imagem_mime
        )
        return success_response(
            animal,
            "Solicitação enviada. Ela ficará pendente até a análise do administrador.",
            201
        )
    except SQLAlchemyError:
        return _database_error("Falha ao salvar solicitação de animal.",
                               "Não foi possível salvar o cadastro.")


@animais_perdidos_bp.route(
    "/animais-perdidos/<int:animal_id>/status",
    methods=["PATCH"]
)
def patch_status_animal_perdido(animal_id):
    if session.get("role") not in ("admin", "user") or session.get("usuario_id") is None:
        return error_response("Entre na sua conta para alterar a publicação.", "UNAUTHORIZED", status=401)

    dados = request.get_json(silent=True) or {}
    if dados.get("status") != "Encontrado":
        return error_response(
            "A ação disponível é marcar o animal como encontrado.",
            "VALIDATION_ERROR",
            status=400
        )

    try:
        outcome, animal = marcar_animal_encontrado(
            animal_id, session.get("usuario_id")
        )
        if outcome == "updated":
            animal["pode_marcar_encontrado"] = False
            return success_response(animal, "Publicação atualizada para encontrado.")
        if outcome == "not_found":
            return error_response("Animal não encontrado.", "NOT_FOUND", status=404)
        if outcome == "forbidden":
            return error_response(
                "Somente quem criou esta publicação pode marcá-la como encontrada.",
                "FORBIDDEN",
                status=403
            )
        if outcome == "not_published":
            return error_response(
                "A publicação ainda aguarda aprovação administrativa.",
                "NOT_PUBLISHED",
                status=409
            )
        return error_response(
            "Esta publicação já está marcada como encontrada.",
            "ALREADY_FOUND",
            status=409
        )
    except SQLAlchemyError:
        return _database_error("Falha ao atualizar estado da publicação de animal.",
                               "Não foi possível atualizar a publicação.")




@animais_perdidos_bp.route(
    "/animais-perdidos/<int:animal_id>/imagem",
    methods=["GET"]
)
def imagem_animal(animal_id):
    admin = _admin_only()
    try:
        imagem = obter_imagem_animal(animal_id, permitir_pendente=admin)
        if not imagem:
            response = error_response(
                "Imagem não encontrada.",
                "NOT_FOUND",
                status=404
            )
            return _private_no_store(response) if admin else response

        blob, mime = imagem
        response = send_file(
            BytesIO(blob),
            mimetype=mime,
            max_age=None if admin else 3600
        )
        if admin:
            # Never let an admin's view of a pending photo enter a shared cache.
            response.headers["Cache-Control"] = "private, no-store"
        return _private_no_store(response) if admin else response
    except SQLAlchemyError:
        response = _database_error("Falha ao carregar imagem de animal.",
                                   "Não foi possível carregar a imagem.")
        return _private_no_store(response) if admin else response


@animais_perdidos_bp.route(
    "/animais-perdidos/<int:animal_id>",
    methods=["PUT"]
)
def put_animal_perdido(animal_id):
    if not _admin_only():
        return _private_no_store(error_response(
            "Acesso não autorizado.",
            "UNAUTHORIZED",
            status=401
        ))

    try:
        existente = buscar_animal(animal_id)
    except SQLAlchemyError:
        return _private_no_store(_database_error(
            "Falha ao consultar animal para edição administrativa.",
            "Não foi possível carregar o cadastro."
        ))
    if not existente:
        return _private_no_store(error_response(
            "Animal não encontrado.",
            "NOT_FOUND",
            status=404
        ))

    dados, erros = _validar_campos(request.form)

    imagem_blob = imagem_mime = None
    alterar_imagem = False
    remover_imagem = request.form.get("remover_imagem") == "1"

    upload = request.files.get("imagem")
    if upload and upload.filename:
        imagem_blob, imagem_mime, erro_imagem = _ler_imagem(upload)
        alterar_imagem = not bool(erro_imagem)
        if erro_imagem:
            erros["imagem"] = erro_imagem

    if erros:
        return _private_no_store(error_response(
            "Verifique os campos da edição.",
            "VALIDATION_ERROR",
            erros,
            400
        ))

    dados["autor"] = existente["autor"]

    try:
        atualizado = atualizar_animal(
            animal_id,
            dados,
            imagem_blob=imagem_blob,
            imagem_mime=imagem_mime,
            alterar_imagem=alterar_imagem,
            remover_imagem=remover_imagem
        )
        return _private_no_store(success_response(
            atualizado,
            "Cadastro atualizado com sucesso."
        ))
    except SQLAlchemyError:
        return _private_no_store(_database_error(
            "Falha ao atualizar cadastro de animal.",
            "Não foi possível atualizar o cadastro."
        ))


@animais_perdidos_bp.route(
    "/animais-perdidos/<int:animal_id>",
    methods=["DELETE"]
)
def delete_animal_perdido(animal_id):
    if not _admin_only():
        return _private_no_store(error_response(
            "Acesso não autorizado.",
            "UNAUTHORIZED",
            status=401
        ))

    try:
        if not excluir_animal(animal_id):
            return _private_no_store(error_response(
                "Animal não encontrado.",
                "NOT_FOUND",
                status=404
            ))
        return _private_no_store(("", 204))
    except SQLAlchemyError:
        return _private_no_store(_database_error(
            "Falha ao excluir cadastro de animal.",
            "Não foi possível excluir o cadastro."
        ))
