"""
test_crud.py — Testes automatizados do projeto Vozes que não podem gritar
========================================================================
Técnicas Aplicadas:
- Teste de Integração Bottom-Up (Unitário -> Controller/API -> Sistema)
- Teste de Integração Incremental (Módulo de Auth -> Notícias -> Módulos Sociais -> Cache e Fallback)
- Suporte a Múltiplos Formatos de Imagem (PNG, JPG, JPEG, WEBP, GIF, SVG, BMP, AVIF)
- Validação de Cache Otimizado e Fallback Gracioso sem Interrupção do Serviço
- Melhoria no Tratamento de Erros e Formato Padronizado de Diagnóstico JSON

Execução:
    docker compose exec server pytest -v test_crud.py
"""

import io
import os
import struct
import time
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
import requests

if os.getenv('APP_ENV') != 'testing':
    raise RuntimeError('Os testes de integração só podem rodar em APP_ENV=testing.')
if os.getenv('TEST_ISOLATION_PREFLIGHT') != 'passed':
    raise RuntimeError('Execute a suíte somente pelo runner após o preflight de isolamento.')

BASE_URL = os.getenv('BASE_URL', '').rstrip('/')
if BASE_URL != 'http://app:8080':
    raise RuntimeError('BASE_URL deve apontar exclusivamente para o serviço isolado http://app:8080.')
API = f"{BASE_URL}/api"
ADMIN_EMAIL = os.getenv('ROOT_EMAIL', 'admin@sistema.com')
ADMIN_PASSWORD = os.getenv('ROOT_PASSWORD', 'admin123')


def get_admin_session():
    s = requests.Session()
    r = s.post(f"{API}/login", json={"email": ADMIN_EMAIL, "senha": ADMIN_PASSWORD})
    assert r.status_code == 200, f"Login admin falhou: {r.text}"
    return s


def get_user_session():
    ts = str(int(time.time() * 1000))
    email = f"user.{ts}@maustratos.test"
    senha = "SenhaUser@123"

    r_create = requests.post(f"{API}/usuarios", json={
        "nome_usuario": f"User {ts}",
        "email": email,
        "senha": senha
    })
    assert r_create.status_code == 201, f"Cadastro usuário falhou: {r_create.text}"

    s = requests.Session()
    r_login = s.post(f"{API}/login", json={"email": email, "senha": senha})
    assert r_login.status_code == 200, f"Login usuário falhou: {r_login.text}"
    return s, r_create.json()["data"]["id"]


def construir_png(cor_rgba, texto_extra_bytes=0):
    """Gera PNG 1x1 válido; o chunk de texto permite testar uploads maiores."""
    def chunk(tipo, conteudo):
        crc = zlib.crc32(tipo + conteudo) & 0xffffffff
        return struct.pack('>I', len(conteudo)) + tipo + conteudo + struct.pack('>I', crc)

    assinatura = b'\x89PNG\r\n\x1a\n'
    cabecalho = struct.pack('>IIBBBBB', 1, 1, 8, 6, 0, 0, 0)
    pixels = zlib.compress(b'\x00' + bytes(cor_rgba))
    png = assinatura + chunk(b'IHDR', cabecalho) + chunk(b'IDAT', pixels)
    if texto_extra_bytes:
        texto = b'Comentario\x00' + b'A' * texto_extra_bytes
        png += chunk(b'tEXt', texto)
    return png + chunk(b'IEND', b'')


# ===========================================================================
# 1. TESTE BOTTOM-UP: NÍVEL 1 — UNIDADE & AUXILIARES (Cache, Mime, Diagnóstico)
# ===========================================================================

class TestBottomUpUnidade:
    def test_detect_image_mime_multiplos_formatos(self):
        """Bottom-up: Testa função utilitária de detecção dinâmica de MIME types."""
        from utils import detect_image_mime

        # PNG Magic Bytes
        png_bytes = b'\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR'
        ok, mime = detect_image_mime('teste.png', 'image/png', png_bytes)
        assert ok is True
        assert mime == 'image/png'

        # JPEG Magic Bytes
        jpg_bytes = b'\xff\xd8\xff\xe0\x00\x10JFIF'
        ok, mime = detect_image_mime('foto.jpg', 'image/jpeg', jpg_bytes)
        assert ok is True
        assert mime == 'image/jpeg'

        # WEBP Magic Bytes
        webp_bytes = b'RIFF\x00\x00\x00\x00WEBPVP8 '
        ok, mime = detect_image_mime('imagem.webp', 'image/webp', webp_bytes)
        assert ok is True
        assert mime == 'image/webp'

        # GIF Magic Bytes
        gif_bytes = b'GIF89a\x01\x00\x01\x00'
        ok, mime = detect_image_mime('animacao.gif', 'image/gif', gif_bytes)
        assert ok is True
        assert mime == 'image/gif'

        # SVG Text
        svg_bytes = b'<svg xmlns="http://www.w3.org/2000/svg"><circle r="5"/></svg>'
        ok, mime = detect_image_mime('vetor.svg', 'image/svg+xml', svg_bytes)
        assert ok is True
        assert mime == 'image/svg+xml'

        # Arquivo Não Imagem (deve falhar na validação)
        txt_bytes = b'Este eh um arquivo de texto simples e nao uma imagem.'
        ok, mime = detect_image_mime('documento.txt', 'text/plain', txt_bytes)
        assert ok is False

    def test_graceful_cache_fallback_sem_excecao(self):
        """Bottom-up: Testa o módulo de cache garantindo resiliência se a conexão falhar."""
        from config.cache import GracefulCache

        # Instancia cache apontando para porta inválida (simulando Memcached offline)
        bad_cache = GracefulCache(host='127.0.0.1', port=59999)
        
        # Leitura, escrita e flush devem retornar None/False sem estourar exceção para o caller
        assert bad_cache.get('qualquer_chave') is None
        assert bad_cache.set('qualquer_chave', {'dados': 1}) is False
        assert bad_cache.delete('qualquer_chave') is False
        assert bad_cache.flush() is False

    def test_cache_desativado_nao_tenta_conectar(self):
        """O perfil local sem Memcached deve operar sem tentar abrir conexão."""
        from config.cache import GracefulCache

        disabled_cache = GracefulCache(host='host-inexistente', enabled=False)
        assert disabled_cache.get_client() is None
        assert disabled_cache.get('chave') is None
        assert disabled_cache.set('chave', {'dados': 1}) is False


# ===========================================================================
# 2. TESTE INCREMENTAL: INCREMENTO 1 — AUTH & SEGURANÇA
# ===========================================================================

class TestIncrementalAuthESeguranca:
    def test_health_check_resiliencia(self):
        r = requests.get(f"{BASE_URL}/health")
        assert r.status_code in (200, 500)
        data = r.json()
        assert 'status' in data
        assert 'checks' in data

    def test_visitante_bloqueado_na_api_noticias(self):
        r = requests.get(f"{API}/noticias")
        assert r.status_code == 401
        assert r.json()["success"] is False
        assert r.json()["code"] == "UNAUTHORIZED"

    def test_redirecionamento_pagina_restrita(self):
        r = requests.get(f"{BASE_URL}/noticias", allow_redirects=False)
        assert r.status_code == 302
        assert '/login' in r.headers['Location']

    def test_usuario_comum_bloqueado_de_criar_noticia(self):
        user_s, _ = get_user_session()
        r = user_s.post(f"{API}/noticias", data={
            "titulo": "Tentativa não autorizada",
            "corpo": "Sem permissão de admin"
        })
        assert r.status_code == 403
        assert r.json()["code"] == "FORBIDDEN"


# ===========================================================================
# 3. TESTE INCREMENTAL: INCREMENTO 2 — MULTI-FORMATO DE IMAGEM & NOTÍCIAS
# ===========================================================================

class TestMultiFormatosDeImagemENoticias:
    TS = str(int(time.time() * 1000))
    created_id = None

    def test_upload_imagem_png(self):
        admin_s = get_admin_session()
        png_bytes = bytes([
            0x89,0x50,0x4e,0x47,0x0d,0x0a,0x1a,0x0a,0x00,0x00,0x00,0x0d,
            0x49,0x48,0x44,0x52,0x00,0x00,0x00,0x01,0x00,0x00,0x00,0x01,
            0x08,0x02,0x00,0x00,0x00,0x90,0x77,0x53,0xde,0x00,0x00,0x00,
            0x0c,0x49,0x44,0x41,0x54,0x08,0xd7,0x63,0xf8,0xff,0xff,0x3f,
            0x00,0x05,0xfe,0x02,0xfe,0xdc,0xcc,0x59,0xe7,0x00,0x00,0x00,
            0x00,0x49,0x45,0x4e,0x44,0xae,0x42,0x60,0x82
        ])
        r = admin_s.post(
            f"{API}/noticias",
            data={'titulo': f'Notícia PNG {self.TS}', 'corpo': 'Teste com imagem PNG.'},
            files={'imagem': ('imagem.png', io.BytesIO(png_bytes), 'image/png')}
        )
        assert r.status_code == 201, r.text
        nid = r.json()['data']['id']
        TestMultiFormatosDeImagemENoticias.created_id = nid

        # Valida endpoint e MIME Type
        r_img = admin_s.get(f"{BASE_URL}/api/noticias/{nid}/imagem")
        assert r_img.status_code == 200
        assert 'image/png' in r_img.headers.get('Content-Type', '')

    def test_upload_imagem_jpeg(self):
        admin_s = get_admin_session()
        jpg_bytes = b'\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x01\x00`\x00`\x00\x00\xff\xdb\x00C\x00\x08\x06\x06\x07\x06\x05\x08\x07\x07\x07\x09\x09\x08\n\x0c\x14\r\x0c\x0b\x0b\x0c\x19\x12\x13\x0f\x14\x1d\x1a\x1f\x1e\x1d\x1a\x1c\x1c $.\' ",#\x1c\x1c(7),01444\x1f\'9=82<.342\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00\xff\xc4\x00\x1f\x00\x00\x01\x05\x01\x01\x01\x01\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x01\x02\x03\x04\x05\x06\x07\x08\t\n\x0b\xff\xda\x00\x08\x01\x01\x00\x00?\x00\xbf\x00\xff\xd9'
        r = admin_s.post(
            f"{API}/noticias",
            data={'titulo': f'Notícia JPEG {self.TS}', 'corpo': 'Teste com imagem JPEG.'},
            files={'imagem': ('foto.jpg', io.BytesIO(jpg_bytes), 'image/jpeg')}
        )
        assert r.status_code == 201, r.text
        nid = r.json()['data']['id']

        r_img = admin_s.get(f"{BASE_URL}/api/noticias/{nid}/imagem")
        assert r_img.status_code == 200
        assert 'image/jpeg' in r_img.headers.get('Content-Type', '')

        # Cleanup
        admin_s.delete(f"{API}/noticias/{nid}")

    def test_upload_imagem_webp(self):
        admin_s = get_admin_session()
        webp_bytes = b'RIFF\x18\x00\x00\x00WEBPVP8 \x0c\x00\x00\x000\x01\x00\x9d\x01\x2a\x01\x00\x01\x00\x02\x000\x25\xa4\x00'
        r = admin_s.post(
            f"{API}/noticias",
            data={'titulo': f'Notícia WEBP {self.TS}', 'corpo': 'Teste com imagem WEBP.'},
            files={'imagem': ('imagem.webp', io.BytesIO(webp_bytes), 'image/webp')}
        )
        assert r.status_code == 201, r.text
        nid = r.json()['data']['id']

        r_img = admin_s.get(f"{BASE_URL}/api/noticias/{nid}/imagem")
        assert r_img.status_code == 200
        assert 'image/webp' in r_img.headers.get('Content-Type', '')

        # Cleanup
        admin_s.delete(f"{API}/noticias/{nid}")

    def test_upload_imagem_svg(self):
        admin_s = get_admin_session()
        svg_bytes = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10" fill="red"/></svg>'
        r = admin_s.post(
            f"{API}/noticias",
            data={'titulo': f'Notícia SVG {self.TS}', 'corpo': 'Teste com arquivo SVG.'},
            files={'imagem': ('icone.svg', io.BytesIO(svg_bytes), 'image/svg+xml')}
        )
        assert r.status_code == 201, r.text
        nid = r.json()['data']['id']

        r_img = admin_s.get(f"{BASE_URL}/api/noticias/{nid}/imagem")
        assert r_img.status_code == 200
        assert 'image/svg+xml' in r_img.headers.get('Content-Type', '')

        # Cleanup
        admin_s.delete(f"{API}/noticias/{nid}")

    def test_rejeicao_de_arquivo_nao_imagem(self):
        admin_s = get_admin_session()
        file_bytes = b"echo 'hacked' > /tmp/malicious.sh"
        r = admin_s.post(
            f"{API}/noticias",
            data={'titulo': 'Script Malicioso', 'corpo': 'Tentativa de upload de script.'},
            files={'imagem': ('script.sh', io.BytesIO(file_bytes), 'text/plain')}
        )
        assert r.status_code == 400
        body = r.json()
        assert body['success'] is False
        assert body['code'] == 'INVALID_IMAGE_FORMAT'

    def test_list_noticias_pre_cadastradas(self):
        user_s, _ = get_user_session()
        r = user_s.get(f"{API}/noticias?limit=50")
        assert r.status_code == 200
        items = r.json()['data']
        assert len(items) >= 12
        # Verifica se todas as notícias possuem imagem associada
        com_imagem = [n for n in items if n.get('imagem_url')]
        assert len(com_imagem) >= 12


# ===========================================================================
# 4. TESTE INCREMENTAL: INCREMENTO 3 — INTERATIVIDADE SOCIAL (Comentários & Curtidas)
# ===========================================================================

class TestInteratividadeSocial:
    def test_curtidas_e_comentarios_com_seguranca(self):
        admin_s = get_admin_session()
        user_s, user_id = get_user_session()

        # Cria notícia
        r_not = admin_s.post(f"{API}/noticias", data={
            'titulo': 'Notícia Social Teste',
            'corpo': 'Corpo da notícia para testes sociais.'
        })
        assert r_not.status_code == 201
        nid = r_not.json()['data']['id']

        # Curtir
        r_curt = user_s.post(f"{API}/noticias/{nid}/curtida")
        assert r_curt.status_code == 200
        assert r_curt.json()['data']['curtidas_count'] >= 1

        # Comentar com higienização de XSS
        r_com = user_s.post(f"{API}/noticias/{nid}/comentarios", json={
            'texto': "<script>alert('hack')</script>Comentário seguro."
        })
        assert r_com.status_code == 201
        assert '&lt;script&gt;' in r_com.json()['data']['texto']

        # O admin usa um registro real de usuarios para satisfazer as FKs das
        # interações sociais sem remover a integridade referencial do schema.
        admin_like = admin_s.post(f"{API}/noticias/{nid}/curtida")
        assert admin_like.status_code == 200, admin_like.text
        assert admin_like.json()['data']['curtido_pelo_usuario'] is True

        admin_comment_text = 'Comentário publicado pela conta administrativa.'
        admin_comment = admin_s.post(f"{API}/noticias/{nid}/comentarios", json={
            'texto': admin_comment_text
        })
        assert admin_comment.status_code == 201, admin_comment.text
        assert admin_comment.json()['data']['texto'] == admin_comment_text
        assert isinstance(admin_comment.json()['data']['usuario_id'], int)
        admin_user_id = admin_comment.json()['data']['usuario_id']
        assert admin_s.delete(f"{API}/usuarios/{admin_user_id}").status_code == 409

        admin_comments = admin_s.get(f"{API}/noticias/{nid}/comentarios")
        assert admin_comments.status_code == 200, admin_comments.text
        assert any(
            comment['texto'] == admin_comment_text
            for comment in admin_comments.json()['data']
        )

        admin_unlike = admin_s.delete(f"{API}/noticias/{nid}/curtida")
        assert admin_unlike.status_code == 200, admin_unlike.text
        assert admin_unlike.json()['data']['curtido_pelo_usuario'] is False

        # Cleanup
        admin_s.delete(f"{API}/noticias/{nid}")
        admin_s.delete(f"{API}/usuarios/{user_id}")


# ===========================================================================
# 5. TESTE INCREMENTAL: INCREMENTO 4 — CACHE & FALLBACK GRACIOSO
# ===========================================================================

class TestCacheEOtimizacao:
    def test_list_noticias_com_cache(self):
        user_s, _ = get_user_session()
        # Primeira requisição (popula cache)
        r1 = user_s.get(f"{API}/noticias?limit=5")
        assert r1.status_code == 200
        
        # Segunda requisição (servida via Memcached ou DB fallback transparente)
        r2 = user_s.get(f"{API}/noticias?limit=5")
        assert r2.status_code == 200
        assert r1.json()['data'] == r2.json()['data']

    def test_invalida_cache_ao_criar_nova_noticia(self):
        admin_s = get_admin_session()
        user_s, _ = get_user_session()

        # Chama listagem para aquecer cache
        user_s.get(f"{API}/noticias?limit=10")

        # Cria nova notícia
        r_new = admin_s.post(f"{API}/noticias", data={
            'titulo': 'Notícia Invalidação Cache',
            'corpo': 'Testando expiração do cache.'
        })
        assert r_new.status_code == 201
        nid = r_new.json()['data']['id']

        # Busca atualizada deve refletir novo item
        r_list = user_s.get(f"{API}/noticias?limit=50")
        titulos = [n['titulo'] for n in r_list.json()['data']]
        assert 'Notícia Invalidação Cache' in titulos

        # Cleanup
        admin_s.delete(f"{API}/noticias/{nid}")


# ===========================================================================
# 6. TESTE DE ERROS & DIAGNÓSTICO HTTP
# ===========================================================================

class TestTratamentoErrosEDiagnostico:
    def test_404_api_retorna_json_padronizado(self):
        r = requests.get(f"{API}/rota_que_nao_existe")
        assert r.status_code == 404
        body = r.json()
        assert body['success'] is False
        assert body['code'] == 'NOT_FOUND'

    def test_405_metodo_nao_permitido(self):
        admin_s = get_admin_session()
        r = admin_s.post(f"{API}/noticias/1/imagem")
        assert r.status_code == 405
        body = r.json()
        assert body['success'] is False
        assert body['code'] == 'METHOD_NOT_ALLOWED'


class TestRegistroDenuncia:
    def test_registro_retorna_confirmacao_e_dados_persistidos(self):
        admin_session = get_admin_session()
        titulo = f'Teste de registro {int(time.time() * 1000)}'
        payload = {
            'titulo': titulo,
            'corpo': 'Relato temporário criado pela suíte de integração.',
            'tipo_denuncia': 'Animal doméstico',
            'nivel_urgencia': 'Ferimento grave',
            'situacao_ocorrencia': 'violencia_em_andamento',
        }
        created_ids = []

        try:
            response = requests.post(f'{API}/ajuda', json=payload)
            assert response.status_code == 201, response.text
            body = response.json()
            assert body['success'] is True
            assert body['message'] == 'Denúncia registrada com sucesso.'
            assert body['data']['titulo'] == titulo
            assert body['data']['orientacao_imediata']
            assert body['data']['situacao_ocorrencia'] == 'violencia_em_andamento'
            assert body['data']['canal_recomendado']['telefones'][0]['numero'] == '190'

            record_id = body['data']['id']
            created_ids.append(record_id)
            assert requests.get(f'{API}/ajuda/{record_id}').status_code == 403
            persisted = admin_session.get(f'{API}/ajuda/{record_id}')
            assert persisted.status_code == 200, persisted.text
            assert persisted.json()['data']['corpo'] == payload['corpo']
        finally:
            # If the POST committed but its response was malformed, locate and
            # remove only this unique test row so the integration suite is safe.
            try:
                if not created_ids:
                    listing = admin_session.get(f'{API}/ajuda?limit=100').json()
                    created_ids.extend(
                        row['id'] for row in listing.get('data', [])
                        if row.get('titulo') == titulo
                    )
                for record_id in created_ids:
                    admin_session.delete(f'{API}/ajuda/{record_id}')
            except requests.RequestException:
                pass

    def test_encaminhamento_depende_de_tipo_e_situacao(self):
        cases = [
            ('Animal doméstico', 'violencia_em_andamento', '190'),
            ('Animal Silvestre', 'animal_ferido', '193'),
            ('Animal Silvestre', 'relato_passado', '0800 061 8080'),
            ('Animal doméstico', 'relato_passado', '(11) 3338-0155'),
        ]
        admin = get_admin_session()
        record_ids = []
        try:
            for tipo, situacao, telefone in cases:
                response = requests.post(f'{API}/ajuda', json={
                    'titulo': f'Encaminhamento {uuid.uuid4()}',
                    'corpo': 'Relato fictício de integração.',
                    'tipo_denuncia': tipo,
                    'nivel_urgencia': 'Ferimento grave',
                    'situacao_ocorrencia': situacao,
                })
                assert response.status_code == 201, response.text
                record_ids.append(response.json()['data']['id'])
                recommendation = response.json()['data']['canal_recomendado']
                assert any(item['numero'] == telefone for item in recommendation['telefones'])
        finally:
            for record_id in record_ids:
                admin.delete(f'{API}/ajuda/{record_id}')

    def test_reenvio_da_mesma_denuncia_nao_cria_duplicata_e_permite_confirmar(self):
        key = str(uuid.uuid4())
        payload = {
            'titulo': f'Teste idempotente {key}',
            'corpo': 'Relato temporário para testar reenvio seguro.',
            'tipo_denuncia': 'Animal doméstico',
            'nivel_urgencia': 'Ferimento grave',
            'idempotency_key': key,
        }
        record_id = None
        try:
            first = requests.post(f'{API}/ajuda', json=payload)
            assert first.status_code == 201, first.text
            record_id = first.json()['data']['id']

            retry = requests.post(f'{API}/ajuda', json=payload)
            assert retry.status_code == 200, retry.text
            assert retry.json()['data']['id'] == record_id

            changed_payload = {**payload, 'corpo': 'Conteúdo diferente com a mesma chave.'}
            conflict = requests.post(f'{API}/ajuda', json=changed_payload)
            assert conflict.status_code == 409, conflict.text

            confirmation = requests.get(f'{API}/ajuda/confirmar/{key}')
            assert confirmation.status_code == 200, confirmation.text
            assert confirmation.json()['data']['id'] == record_id
        finally:
            if record_id is not None:
                requests.delete(f'{API}/ajuda/{record_id}')


class TestPreviewsPublicasDaHome:
    def test_homepage_exibe_areas_e_carrega_script_de_previa(self):
        response = requests.get(BASE_URL)
        assert response.status_code == 200, response.text
        assert 'id="container-noticias-preview"' in response.text
        assert 'id="container-animais-encontrados"' in response.text
        assert 'Publico/home-previews.js' in response.text

    def test_endpoints_de_previa_sao_publicos_e_limitados(self):
        noticias = requests.get(f"{API}/preview/noticias")
        assert noticias.status_code == 200, noticias.text
        news_rows = noticias.json()["data"]
        assert noticias.json()["success"] is True
        assert len(news_rows) <= 3
        assert all(set(row) == {"titulo", "resumo", "data_hora"} for row in news_rows)

        animais = requests.get(f"{API}/preview/animais-encontrados")
        assert animais.status_code == 200, animais.text
        animal_rows = animais.json()["data"]
        assert animais.json()["success"] is True
        assert len(animal_rows) <= 3
        assert all(
            not ({"contato", "autor", "usuario_id"} & set(row))
            for row in animal_rows
        )


class TestPropriedadeEStatusAnimalPerdido:
    def test_somente_autor_pode_marcar_animal_como_encontrado(self):
        owner_session, owner_id = get_user_session()
        other_session, other_id = get_user_session()
        admin_session = get_admin_session()
        created_id = None
        payload = {
            'nome': f'Animal de teste {owner_id}',
            'especie': 'Cachorro',
            'sexo': 'Não informado',
            'descricao': 'Cadastro temporário para testar a propriedade.',
            'local': 'Local de teste',
            'data_ocorrido': '2026-10-17',
            'contato': 'teste@example.invalid',
            'status': 'Perdido',
        }

        try:
            public_page = requests.get(f'{BASE_URL}/animais-perdidos')
            assert public_page.status_code == 200, public_page.text
            assert 'Entrar na conta' in public_page.text
            assert 'id="formAnimalPerdido"' not in public_page.text

            anonymous = requests.post(f'{API}/animais-perdidos', data=payload)
            assert anonymous.status_code == 401, anonymous.text

            owner_page = owner_session.get(f'{BASE_URL}/animais-perdidos')
            assert owner_page.status_code == 200, owner_page.text
            assert 'id="formAnimalPerdido"' in owner_page.text

            image_bytes = construir_png((20, 120, 210, 255))
            created = owner_session.post(
                f'{API}/animais-perdidos', data=payload,
                files={'imagem': ('pendente.png', io.BytesIO(image_bytes), 'image/png')},
            )
            assert created.status_code == 201, created.text
            body = created.json()['data']
            created_id = body['id']
            assert body['autor']
            assert body['status'] == 'Perdido'
            assert body['status_aprovacao'] == 'Pendente'

            public_rows = owner_session.get(f'{API}/animais-perdidos?limit=50').json()['data']
            assert all(item['id'] != created_id for item in public_rows)
            pending_admin = admin_session.get(f'{API}/admin/animais-perdidos')
            assert pending_admin.status_code == 200, pending_admin.text
            assert any(
                item['id'] == created_id and item['status_aprovacao'] == 'Pendente'
                for item in pending_admin.json()['data']
            )
            assert other_session.get(f'{API}/admin/animais-perdidos').status_code == 403
            assert other_session.patch(
                f'{API}/admin/animais-perdidos/{created_id}/aprovacao',
                json={'decisao': 'Aprovado'},
            ).status_code == 403

            image_url = f'{API}/animais-perdidos/{created_id}/imagem'
            assert requests.get(image_url).status_code == 404
            assert owner_session.get(image_url).status_code == 404
            pending_image = admin_session.get(image_url)
            assert pending_image.status_code == 200
            assert pending_image.content == image_bytes
            assert pending_image.headers.get('Cache-Control') == 'private, no-store'

            premature_found = owner_session.patch(
                f'{API}/animais-perdidos/{created_id}/status',
                json={'status': 'Encontrado'},
            )
            assert premature_found.status_code == 409, premature_found.text
            assert premature_found.json()['code'] == 'NOT_PUBLISHED'

            approved = admin_session.patch(
                f'{API}/admin/animais-perdidos/{created_id}/aprovacao',
                json={'decisao': 'Aprovado'},
            )
            assert approved.status_code == 200, approved.text
            assert approved.json()['data']['status_aprovacao'] == 'Aprovado'
            public_rows = owner_session.get(f'{API}/animais-perdidos?limit=50').json()['data']
            own_record = next(item for item in public_rows if item['id'] == created_id)
            assert own_record['pode_marcar_encontrado'] is True
            assert requests.get(image_url).status_code == 200

            anonymous_update = requests.patch(
                f'{API}/animais-perdidos/{created_id}/status',
                json={'status': 'Encontrado'}
            )
            assert anonymous_update.status_code == 401, anonymous_update.text

            forbidden = other_session.patch(
                f'{API}/animais-perdidos/{created_id}/status',
                json={'status': 'Encontrado'}
            )
            assert forbidden.status_code == 403, forbidden.text
            still_lost = owner_session.get(f'{API}/animais-perdidos?limit=50').json()['data']
            assert next(item for item in still_lost if item['id'] == created_id)['status'] == 'Perdido'

            found = owner_session.patch(
                f'{API}/animais-perdidos/{created_id}/status',
                json={'status': 'Encontrado'}
            )
            assert found.status_code == 200, found.text
            assert found.json()['data']['status'] == 'Encontrado'

            public_preview = requests.get(f'{API}/preview/animais-encontrados')
            assert public_preview.status_code == 200, public_preview.text
            preview_record = next(
                item for item in public_preview.json()['data']
                if item['id'] == created_id
            )
            assert preview_record['nome'] == payload['nome']
            assert 'contato' not in preview_record

            other_listing = other_session.get(f'{API}/animais-perdidos?limit=50').json()['data']
            other_record = next(item for item in other_listing if item['id'] == created_id)
            assert other_record['status'] == 'Encontrado'
            assert other_record['pode_marcar_encontrado'] is False
        finally:
            if created_id is not None:
                admin_session.delete(f'{API}/animais-perdidos/{created_id}')
            admin_session.delete(f'{API}/usuarios/{owner_id}')
            admin_session.delete(f'{API}/usuarios/{other_id}')


    def test_admin_negar_exclui_solicitacao_sem_afetar_outro_animal(self):
        owner, user_id = get_user_session()
        admin = get_admin_session()
        base_payload = {
            'especie': 'Gato', 'sexo': 'Não informado',
            'descricao': 'Cadastro temporário para testar a negação.',
            'local': 'Local de teste', 'data_ocorrido': '2026-10-17',
            'contato': 'teste@example.invalid', 'status': 'Perdido',
        }
        image_bytes = construir_png((180, 45, 90, 255))
        created_ids = []
        try:
            for suffix in ('negado', 'preservado'):
                payload = {**base_payload, 'nome': f'{suffix}-{uuid.uuid4().hex}'}
                created = owner.post(
                    f'{API}/animais-perdidos', data=payload,
                    files={'imagem': (f'{suffix}.png', io.BytesIO(image_bytes), 'image/png')},
                )
                assert created.status_code == 201, created.text
                created_ids.append(created.json()['data']['id'])

            denied_id, preserved_id = created_ids
            denied = admin.patch(
                f'{API}/admin/animais-perdidos/{denied_id}/aprovacao',
                json={'decisao': 'Negado'},
            )
            assert denied.status_code == 200, denied.text
            assert denied.json()['data']['status_aprovacao'] == 'Negado'
            assert denied.json()['message'] == 'Solicitação negada e excluída.'

            admin_rows = admin.get(f'{API}/admin/animais-perdidos').json()['data']
            assert all(item['id'] != denied_id for item in admin_rows)
            assert any(item['id'] == preserved_id for item in admin_rows)
            assert requests.get(f'{API}/animais-perdidos?limit=50').status_code == 200
            assert all(
                item['id'] not in created_ids
                for item in requests.get(f'{API}/animais-perdidos?limit=50').json()['data']
            )
            assert admin.get(f'{API}/animais-perdidos/{denied_id}/imagem').status_code == 404
            preserved_image = admin.get(f'{API}/animais-perdidos/{preserved_id}/imagem')
            assert preserved_image.status_code == 200
            assert preserved_image.content == image_bytes

            repeated = admin.patch(
                f'{API}/admin/animais-perdidos/{denied_id}/aprovacao',
                json={'decisao': 'Aprovado'},
            )
            assert repeated.status_code == 409
        finally:
            for animal_id in created_ids:
                admin.delete(f'{API}/animais-perdidos/{animal_id}')
            admin.delete(f'{API}/usuarios/{user_id}')


class TestProtecoesAprovacaoAnimal:
    def test_autorizacao_cabecalhos_preview_e_acesso_direto(self):
        owner, owner_id = get_user_session()
        other, other_id = get_user_session()
        admin = get_admin_session()
        payload = {
            'nome': f'Pendente-{uuid.uuid4().hex}',
            'especie': 'Animal silvestre',
            'descricao': 'Cadastro temporário de teste, ainda não publicado.',
            'local': 'Local de teste',
            'data_ocorrido': '2026-10-17',
            'contato': 'teste@example.invalid',
            'status': 'Encontrado',
        }
        animal_id = None
        try:
            created = owner.post(f'{API}/animais-perdidos', data=payload, files={
                'imagem': ('pendente.png', io.BytesIO(construir_png((20, 90, 150, 255))), 'image/png')
            })
            assert created.status_code == 201, created.text
            animal_id = created.json()['data']['id']

            queue_anon = requests.get(f'{API}/admin/animais-perdidos')
            queue_user = other.get(f'{API}/admin/animais-perdidos')
            queue_admin = admin.get(f'{API}/admin/animais-perdidos')
            for response in (queue_anon, queue_user):
                assert response.status_code == 403
                assert response.headers.get('Cache-Control') == 'private, no-store'
            assert queue_admin.status_code == 200, queue_admin.text
            assert queue_admin.headers.get('Cache-Control') == 'private, no-store'
            assert any(row['id'] == animal_id for row in queue_admin.json()['data'])

            for requester in (requests, other):
                response = requester.patch(
                    f'{API}/admin/animais-perdidos/{animal_id}/aprovacao',
                    json={'decisao': 'Aprovado'},
                )
                assert response.status_code == 403
                assert response.headers.get('Cache-Control') == 'private, no-store'

            invalid = admin.patch(
                f'{API}/admin/animais-perdidos/{animal_id}/aprovacao',
                json={'decisao': 'talvez'},
            )
            assert invalid.status_code == 400
            assert invalid.headers.get('Cache-Control') == 'private, no-store'
            missing = admin.patch(
                f'{API}/admin/animais-perdidos/2147000000/aprovacao',
                json={'decisao': 'Aprovado'},
            )
            assert missing.status_code == 404
            assert missing.headers.get('Cache-Control') == 'private, no-store'

            image_url = f'{API}/animais-perdidos/{animal_id}/imagem'
            assert requests.get(image_url).status_code == 404
            assert other.get(image_url).status_code == 404
            pending_image = admin.get(image_url)
            assert pending_image.status_code == 200
            assert pending_image.headers.get('Cache-Control') == 'private, no-store'

            preview = requests.get(f'{API}/preview/animais-encontrados')
            assert preview.status_code == 200
            assert all(row['id'] != animal_id for row in preview.json()['data'])
            assert requests.get(f'{API}/animais-perdidos/{animal_id}').status_code == 405

            approved = admin.patch(
                f'{API}/admin/animais-perdidos/{animal_id}/aprovacao',
                json={'decisao': 'Aprovado'},
            )
            assert approved.status_code == 200, approved.text
            assert approved.headers.get('Cache-Control') == 'private, no-store'
            repeated = admin.patch(
                f'{API}/admin/animais-perdidos/{animal_id}/aprovacao',
                json={'decisao': 'Negado'},
            )
            assert repeated.status_code == 409
            assert repeated.headers.get('Cache-Control') == 'private, no-store'
        finally:
            if animal_id is not None:
                admin.delete(f'{API}/animais-perdidos/{animal_id}')
            admin.delete(f'{API}/usuarios/{owner_id}')
            admin.delete(f'{API}/usuarios/{other_id}')

    @pytest.mark.parametrize('decisions', [
        ('Aprovado', 'Aprovado'),
        ('Negado', 'Negado'),
        ('Aprovado', 'Negado'),
    ])
    def test_decisoes_concorrentes_tomam_uma_unica_decisao(self, decisions):
        owner, owner_id = get_user_session()
        admin_cleanup = get_admin_session()
        payload = {
            'nome': f'Concorrente-{uuid.uuid4().hex}',
            'especie': 'Cachorro',
            'descricao': 'Cadastro temporário para concorrência.',
            'local': 'Local de teste',
            'data_ocorrido': '2026-10-17',
            'contato': 'teste@example.invalid',
        }
        animal_id = None
        try:
            created = owner.post(f'{API}/animais-perdidos', data=payload)
            assert created.status_code == 201, created.text
            animal_id = created.json()['data']['id']
            barrier = Barrier(2)

            def decide(decision):
                session = get_admin_session()
                barrier.wait(timeout=10)
                return session.patch(
                    f'{API}/admin/animais-perdidos/{animal_id}/aprovacao',
                    json={'decisao': decision},
                    timeout=20,
                )

            with ThreadPoolExecutor(max_workers=2) as pool:
                responses = list(pool.map(decide, decisions))

            assert sorted(response.status_code for response in responses) == [200, 409]
            rows = admin_cleanup.get(f'{API}/admin/animais-perdidos').json()['data']
            surviving = next((row for row in rows if row['id'] == animal_id), None)
            if surviving is not None:
                assert surviving['status_aprovacao'] == 'Aprovado'
            else:
                assert any(response.status_code == 200 and response.json()['data']['status_aprovacao'] == 'Negado'
                           for response in responses)
        finally:
            if animal_id is not None:
                admin_cleanup.delete(f'{API}/animais-perdidos/{animal_id}')
            admin_cleanup.delete(f'{API}/usuarios/{owner_id}')


class TestTelasAdminAtualizadas:
    def test_pagina_ajuda_tem_menu_lateral_e_usuarios_tem_sincronizar(self):
        admin_session = get_admin_session()
        ajuda = admin_session.get(f'{BASE_URL}/ajuda')
        assert ajuda.status_code == 200, ajuda.text
        assert 'class="sidebar' in ajuda.text
        assert 'Denúncias' in ajuda.text

        usuarios = admin_session.get(f'{BASE_URL}/usuarios')
        assert usuarios.status_code == 200, usuarios.text
        assert 'btn-sync-users' in usuarios.text
        assert 'Sincronizar' in usuarios.text

        formulario = admin_session.get(f'{BASE_URL}/ajuda/pedir')
        assert formulario.status_code == 200, formulario.text
        assert 'urgencia-guidance-box' in formulario.text
        assert 'encaminhamento-box' in formulario.text
        assert 'situacao_ocorrencia' in formulario.text
        assert 'ajuda-pedir.js?v=4' in formulario.text

        animais = admin_session.get(f'{BASE_URL}/animais-perdidos/admin')
        assert animais.status_code == 200, animais.text
        assert 'Moderação' in animais.text
        assert 'animais-admin.js?v=2' in animais.text

    def test_consulta_de_denuncias_exige_sessao_administrativa(self):
        resposta = requests.get(f'{API}/ajuda')
        assert resposta.status_code == 403
        assert resposta.json()['code'] == 'UNAUTHORIZED'

    def test_modal_de_noticia_explica_como_substituir_a_imagem(self):
        admin_session = get_admin_session()
        noticias = admin_session.get(f'{BASE_URL}/noticias')
        assert noticias.status_code == 200, noticias.text
        assert 'Para substituir a imagem atual, selecione um novo arquivo.' in noticias.text
        assert 'Se deixar vazio, a imagem existente será mantida.' in noticias.text
        assert 'noticias.js?v=20261114' in noticias.text


class TestEdicaoImagemNoticia:
    def test_substitui_imagem_grande_e_invalida_cache(self):
        admin_session = get_admin_session()
        original = construir_png((220, 30, 30, 255))
        # Faz o corpo multipart ultrapassar 5 MiB, o limite global anterior.
        substituta = construir_png((30, 80, 220, 255), texto_extra_bytes=5 * 1024 * 1024)
        noticia_id = None

        try:
            criada = admin_session.post(
                f'{API}/noticias',
                data={'titulo': f'Foto substituível {uuid.uuid4().hex}', 'corpo': 'Teste temporário.'},
                files={'imagem': ('original.png', io.BytesIO(original), 'image/png')},
            )
            assert criada.status_code == 201, criada.text
            noticia_id = criada.json()['data']['id']
            url_original = criada.json()['data']['imagem_url']
            assert '?v=' in url_original

            imagem_original = admin_session.get(f'{BASE_URL}{url_original}')
            assert imagem_original.status_code == 200
            etag_original = imagem_original.headers['ETag']
            assert imagem_original.content == original

            atualizada = admin_session.put(
                f'{API}/noticias/{noticia_id}',
                data={'titulo': f'Foto substituível {uuid.uuid4().hex}', 'corpo': 'Teste temporário atualizado.'},
                files={'imagem': ('substituta.png', io.BytesIO(substituta), 'image/png')},
            )
            assert atualizada.status_code == 200, atualizada.text
            url_substituta = atualizada.json()['data']['imagem_url']
            assert url_substituta != url_original
            assert '?v=' in url_substituta

            imagem_atualizada = admin_session.get(f'{BASE_URL}{url_substituta}')
            assert imagem_atualizada.status_code == 200
            assert imagem_atualizada.content == substituta
            assert imagem_atualizada.headers['ETag'] != etag_original
            assert 'no-cache' in imagem_atualizada.headers['Cache-Control']

            validacao_antiga = admin_session.get(
                f'{BASE_URL}{url_substituta}', headers={'If-None-Match': etag_original}
            )
            assert validacao_antiga.status_code == 200
            validacao_atual = admin_session.get(
                f'{BASE_URL}{url_substituta}', headers={'If-None-Match': imagem_atualizada.headers['ETag']}
            )
            assert validacao_atual.status_code == 304
        finally:
            if noticia_id is not None:
                admin_session.delete(f'{API}/noticias/{noticia_id}')
