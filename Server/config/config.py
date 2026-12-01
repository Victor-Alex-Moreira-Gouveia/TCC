import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import URL, create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import scoped_session, sessionmaker

logger = logging.getLogger(__name__)

# Use paths rooted at the project so startup works from either the repository
# root or Server/. A local profile can override the Docker .env without changing
# the Compose configuration.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / '.env')
load_dotenv(PROJECT_ROOT / '.env.local', override=True)

APP_ENV = os.getenv('APP_ENV', 'development').strip().lower()

DB_CONFIG = {
    'host': os.getenv('DATABASE_HOST', 'localhost'),
    'port': int(os.getenv('DATABASE_PORT', 3306)),
    'user': os.getenv('DATABASE_USER', 'root'),
    'password': os.getenv('DATABASE_PASSWORD', ''),
    'database': os.getenv('DATABASE_NAME', 'MausTratosDB'),
}

MEMCACHED_HOST = os.getenv('MEMCACHED_HOST', 'memcached')
MEMCACHED_PORT = int(os.getenv('MEMCACHED_PORT', 11211))
CACHE_ENABLED = os.getenv('CACHE_ENABLED', 'true').strip().lower() in {'1', 'true', 'yes', 'on'}

ROOT_USER = os.getenv('ROOT_USERNAME', 'admin')
ROOT_EMAIL = os.getenv('ROOT_EMAIL', 'admin@sistema.com')
ROOT_PASSWORD = os.getenv('ROOT_PASSWORD', 'admin123')

if APP_ENV == 'production':
    required_settings = (
        'DATABASE_PASSWORD',
        'DATABASE_NAME',
        'FLASK_SECRET_KEY',
        'ROOT_EMAIL',
        'ROOT_PASSWORD',
        'ROOT_USERNAME',
    )
    missing_settings = [key for key in required_settings if not os.getenv(key)]
    if missing_settings:
        raise RuntimeError('Variáveis obrigatórias ausentes: ' + ', '.join(missing_settings))
    if DB_CONFIG['user'] != 'tcc_app':
        raise RuntimeError('A aplicação implantada deve usar somente o usuário de banco tcc_app.')
    if DB_CONFIG['database'] != 'MausTratosDB':
        raise RuntimeError('O nome do banco da aplicação deve permanecer MausTratosDB.')
    if ROOT_PASSWORD in {'admin123', 'password', 'changeme'}:
        raise RuntimeError('Defina uma senha administrativa exclusiva antes de iniciar em produção.')

DATABASE_URL = URL.create(
    'mysql+pymysql',
    username=DB_CONFIG['user'],
    password=DB_CONFIG['password'],
    host=DB_CONFIG['host'],
    port=DB_CONFIG['port'],
    database=DB_CONFIG['database'],
)

engine = create_engine(DATABASE_URL, echo=False, pool_pre_ping=True)
SessionFactory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
SessionLocal = scoped_session(SessionFactory)


def get_db():
    """Retorna uma sessão SQLAlchemy do banco."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class AnimalApprovalSchemaMigrationError(RuntimeError):
    """A migração obrigatória de moderação não pôde ser concluída."""


def _ensure_animal_approval_schema(conn):
    try:
        _apply_animal_approval_schema(conn)
    except AnimalApprovalSchemaMigrationError:
        raise
    except Exception as exc:
        raise AnimalApprovalSchemaMigrationError(
            "A migração do schema de aprovação não foi concluída."
        ) from exc


def _run_animal_approval_schema_migration():
    """Run the required approval migration in its own transaction."""
    try:
        with engine.begin() as conn:
            _ensure_animal_approval_schema(conn)
    except AnimalApprovalSchemaMigrationError:
        raise
    except Exception as exc:
        raise AnimalApprovalSchemaMigrationError(
            "A migração do schema de aprovação não foi concluída."
        ) from exc


def _apply_animal_approval_schema(conn):
    """Add the moderation column without rewriting incompatible legacy data."""
    columns = conn.execute(text('SHOW COLUMNS FROM animais_perdidos')).fetchall()
    approval_column = next((row for row in columns if row[0] == 'status_aprovacao'), None)

    if approval_column is None:
        # Existing rows are intentionally published during this one-time add.
        conn.execute(text(
            "ALTER TABLE animais_perdidos ADD COLUMN status_aprovacao "
            "VARCHAR(20) NOT NULL DEFAULT 'Aprovado'"
        ))
        columns = conn.execute(text('SHOW COLUMNS FROM animais_perdidos')).fetchall()
        approval_column = next((row for row in columns if row[0] == 'status_aprovacao'), None)

    if approval_column is None:
        raise RuntimeError('A coluna status_aprovacao não foi criada.')

    column_type = str(approval_column[1]).strip().lower()
    nullable = str(approval_column[2]).strip().upper() != 'NO'
    extra = str(approval_column[5] or '').upper()
    generated_column = (
        'VIRTUAL GENERATED' in extra
        or 'STORED GENERATED' in extra
        or extra.startswith('GENERATED')
    )
    if column_type != 'varchar(20)' or nullable or generated_column:
        nullable_value = 'YES' if nullable else 'NO'
        raise RuntimeError(
            'Schema incompatível em animais_perdidos.status_aprovacao: '
            'esperado VARCHAR(20) NOT NULL sem coluna gerada; '
            f'encontrado tipo={approval_column[1]}, nulo={nullable_value}, '
            f'extra={extra or "(vazio)"}; nenhuma conversão foi feita.'
        )

    if approval_column[4] != 'Pendente':
        # Change only the default; preserve the existing type and stored values.
        conn.execute(text(
            "ALTER TABLE animais_perdidos ALTER COLUMN status_aprovacao "
            "SET DEFAULT 'Pendente'"
        ))

    verified_columns = conn.execute(text('SHOW COLUMNS FROM animais_perdidos')).fetchall()
    verified = next((row for row in verified_columns if row[0] == 'status_aprovacao'), None)
    if (
        verified is None
        or str(verified[1]).strip().lower() != 'varchar(20)'
        or str(verified[2]).strip().upper() != 'NO'
        or verified[4] != 'Pendente'
    ):
        raise RuntimeError(
            'Verificação final de animais_perdidos.status_aprovacao falhou.'
        )

    conn.execute(text(
        'CREATE TABLE IF NOT EXISTS animais_perdidos_negados ('
        'animal_id INT NOT NULL PRIMARY KEY'
        ') ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci'
    ))
    _validate_animal_approval_denials_table(conn)


def _validate_animal_approval_denials_table(conn):
    table_name = "animais_perdidos_negados"
    table_engine = conn.execute(text(
        "SELECT ENGINE FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table_name"
    ), {"table_name": table_name}).scalar_one_or_none()
    if table_engine is None:
        raise AnimalApprovalSchemaMigrationError(
            f"A tabela {table_name} não existe após a criação."
        )

    column = conn.execute(text(
        "SELECT DATA_TYPE, COLUMN_TYPE, IS_NULLABLE, COLUMN_KEY "
        "FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table_name "
        "AND COLUMN_NAME = 'animal_id'"
    ), {"table_name": table_name}).one_or_none()
    if column is None:
        raise AnimalApprovalSchemaMigrationError(
            f"A tabela {table_name} não contém a coluna animal_id."
        )

    data_type, column_type, nullable, column_key = column
    if (
        str(data_type).lower() not in ("int", "integer")
        or "unsigned" in str(column_type).lower()
    ):
        raise AnimalApprovalSchemaMigrationError(
            f"{table_name}.animal_id deve usar INT assinado compatível com Integer."
        )
    if str(nullable).upper() != "NO":
        raise AnimalApprovalSchemaMigrationError(
            f"{table_name}.animal_id deve ser NOT NULL."
        )

    primary_columns = conn.execute(text(
        "SELECT COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table_name "
        "AND CONSTRAINT_NAME = 'PRIMARY' ORDER BY ORDINAL_POSITION"
    ), {"table_name": table_name}).scalars().all()
    if str(column_key).upper() != "PRI" or primary_columns != ["animal_id"]:
        raise AnimalApprovalSchemaMigrationError(
            f"{table_name}.animal_id deve ser a chave primária exclusiva."
        )
    if str(table_engine).lower() != "innodb":
        raise AnimalApprovalSchemaMigrationError(
            f"A tabela {table_name} deve usar InnoDB."
        )


def ensure_ajuda_schema():
    """Realiza migrações seguras: garante colunas novas, seed de notícias e descarta colunas/tabelas abandonadas."""
    import mimetypes

    # Caminho base para as imagens estáticas dentro do container/projeto
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    IMG_DIR = os.path.join(BASE_DIR, 'static', 'img_posts')

    def _read_image(filename):
        """Lê bytes e mime type de uma imagem, retorna (bytes, mime) ou (None, None)."""
        filepath = os.path.join(IMG_DIR, filename)
        if not os.path.isfile(filepath):
            return None, None
        with open(filepath, 'rb') as f:
            data = f.read()
        mime, _ = mimetypes.guess_type(filepath)
        return data, mime or 'image/jpeg'

    SEED_NOTICIAS = [
        {
            'titulo': 'Mais de 100 animais são resgatados em situação de maus-tratos na Grande SP',
            'corpo': 'Mais de 100 animais foram resgatados de uma situação de maus-tratos em um sítio localizado em Mairiporã, na Grande São Paulo.\n\nA ação teve início após uma denúncia registrada em boletim de ocorrência. Policiais da 3ª Delegacia de Crimes contra Animais (Diima) cumpriram mandados de busca e apreensão no local.\n\nAo todo, foram encontrados 125 animais, sendo 60 cães, 55 gatos e 10 porcos. O responsável pelo local é investigado por não prestar os cuidados necessários aos animais.',
            'imagem': 'Imagem1.jpg',
            'data_hora': '2025-08-26 10:00:00',
        },
        {
            'titulo': "'Serial killer' de gatos: homem é preso por suspeita de maus-tratos a animais em São Paulo",
            'corpo': 'Um homem foi preso em Francisco Morato por maus-tratos a 18 animais, ameaça a pessoas e crime ambiental após denúncias de moradores e familiares.\n\nGuardas civis foram até o imóvel e encontraram 18 animais (13 gatos e 5 cães) em estado crítico, além de quatro gatos mortos e restos de animais enterrados.\n\nOs animais vivos foram encaminhados para atendimento veterinário. A polícia solicitou perícia no local e pediu a conversão da prisão em flagrante para preventiva.',
            'imagem': 'Imagem2.png',
            'data_hora': '2025-08-21 10:00:00',
        },
        {
            'titulo': 'Caso Cão Orelha: agressão a cachorro comunitário mobiliza investigação em Florianópolis',
            'corpo': 'Na madrugada entre 3 e 4 de janeiro, o cão comunitário Orelha foi vítima de maus-tratos no bairro Praia Brava, em Florianópolis (SC).\n\nEncontrado por moradores em uma área de mata com graves ferimentos na cabeça, o cão foi socorrido, mas precisou ser submetido à eutanásia devido à severidade das lesões.\n\nO caso ganhou repercussão nacional. Mandados de busca e apreensão foram cumpridos contra suspeitos e pessoas indiciadas por coação de testemunhas.',
            'imagem': 'Imagem3.jpg',
            'data_hora': '2026-01-26 10:00:00',
        },
        {
            'titulo': 'Tutor que cortou patas de cavalo em Bananal é investigado pela Polícia Civil',
            'corpo': 'A morte de um cavalo branco em Bananal, no interior de SP, gerou revolta nacional após imagens mostrarem o animal mutilado com um facão durante uma cavalgada.\n\nO tutor de 21 anos prestou depoimento e alegou acreditar que o equino já estivesse morto ao golpeá-lo, versão contestada por testemunhas.\n\nA Polícia Civil de São Paulo abriu inquérito para apurar as circunstâncias e responsabilidades pelo crime de maus-tratos.',
            'imagem': 'Imagem5.jpg',
            'data_hora': '2025-08-18 10:00:00',
        },
        {
            'titulo': 'China: Advogado de Xangai é acusado de torturar e matar milhares de gatos para vídeos online',
            'corpo': 'Um caso chocante de crueldade contra animais veio à tona em Xangai, onde um advogado local é acusado de torturar e matar felinos desde 2017 para comercializar vídeos na internet.\n\nA descoberta ocorreu após flagrante em um estacionamento subterrâneo por voluntários de proteção animal. Análises indicam mais de 300 vídeos produzidos e cerca de 4.000 gatos vitimados.\n\nOrganizações internacionais e protetores locais cobram punições severas e endurecimento das leis de proteção animal no país.',
            'imagem': 'Imagem6.jpg',
            'data_hora': '2025-09-26 10:00:00',
        },
        {
            'titulo': 'PRF resgata dois bezerros em situação de maus-tratos na BR-116 na Bahia',
            'corpo': 'Dois bezerros foram resgatados pela Polícia Rodoviária Federal (PRF) em ação conjunta com a Agência de Defesa Agropecuária da Bahia (Adab) na BR-116 em Vitória da Conquista.\n\nOs animais eram transportados trancados na gaveta lateral de um caminhão boiadeiro, sem ventilação, higiene ou espaço mínimo de mobilidade.\n\nOs bezerros foram encaminhados para assistência e o motorista assinou um Termo Circunstanciado de Ocorrência (TCO) por crime de maus-tratos.',
            'imagem': 'Imagem7.jpg',
            'data_hora': '2025-08-18 11:00:00',
        },
        {
            'titulo': 'Cavalos mantidos amarrados sob sol forte e feridos geram denúncias em Santarém',
            'corpo': 'Vídeos gravados por moradores do bairro São Cristóvão, em Santarém (PA), mostram dois cavalos mantidos amarrados e abandonados sob sol escaldante em um terreno baldio.\n\nUm dos animais apresentava ferimento visível na pata dianteira e exaustão extrema. Moradores relatam que a situação é recorrente e cobram fiscalização dos órgãos ambientais.',
            'imagem': 'Imagem8.jpg',
            'data_hora': '2025-08-15 10:00:00',
        },
        {
            'titulo': 'Homem é preso com mais de 1 mil aves silvestres no RJ; 180 morreram no transporte',
            'corpo': 'Em uma operação conjunta na BR-040 em Petrópolis, a PRF e a Polícia Federal resgataram 1.080 pássaros silvestres trazidos de Minas Gerais para venda ilegal em feiras no Rio de Janeiro.\n\nAproximadamente 180 aves foram encontradas mortas por asfixia e amontoamento em caixas de madeira e papelão. 820 pássaros com condições de saúde foram reabilitados para soltura.',
            'imagem': 'Imagem9.jpg',
            'data_hora': '2025-09-10 10:00:00',
        },
        {
            'titulo': 'Cão negligenciado com corrente pesada recebe resgate emocionante em Minas Gerais',
            'corpo': 'Denúncias mobilizaram a Sociedade Viçosense de Proteção aos Animais (SOVIPA) e a Polícia Ambiental em uma propriedade rural em Viçosa (MG).\n\nCães eram mantidos acorrentados entre entulhos e sujeira. O cão Ted foi resgatado debilitado e assustado, recebendo tratamento médico veterinário e acolhimento adequado.',
            'imagem': 'Imagem10.jpg',
            'data_hora': '2025-10-15 10:00:00',
        },
        {
            'titulo': '"Zara, a mamãe esqueleto": cadela em pele e osso usa últimas forças para amamentar no lixo em SP',
            'corpo': 'Uma cadela com severo quadro de desnutrição foi resgatada em Itariri (SP) após um pedido de socorro mobilizar voluntários e protetores locais.\n\nMesmo sem forças, Zara se mantinha deitada sob blocos de concreto e entulho para amamentar sua ninhada recém-nascida. A família foi transferida para um centro de reabilitação e adoção.',
            'imagem': 'Imagem4.jpg',
            'data_hora': '2025-06-30 10:00:00',
        },
        {
            'titulo': 'Filhote de anta de 15 dias é resgatado com fratura na pata no interior de SP',
            'corpo': 'Um filhote de anta de apenas 15 dias de vida foi resgatado nas proximidades de Planalto do Sul, interior paulista, apresentando fratura na pata traseira.\n\nO animal recebeu atendimento da Polícia Ambiental e da Associação Protetora dos Animais Silvestres de Assis. Assim que se recuperar, será reintroduzido ao habitat natural.',
            'imagem': 'Imagem12.jpg',
            'data_hora': '2025-09-07 10:00:00',
        },
        {
            'titulo': 'Polícia investiga maus-tratos após descoberta de animais enterrados em terreno em Adamantina',
            'corpo': 'A Polícia Civil de Adamantina (SP) instaurou inquérito para apurar crime ambiental após encontrar corpos de animais de pequeno e grande porte enterrados em um terreno.\n\nAs buscas iniciaram a partir de vídeos gravados por moradores. Cães sobreviventes encontrados no local foram acolhidos por uma ONG parceira.',
            'imagem': 'Imagem13.jpg',
            'data_hora': '2025-10-07 10:00:00',
        },
    ]

    try:
        with engine.begin() as conn:
            # ---------------------------------------------------------------
            # 1. Migração da tabela ajuda
            # ---------------------------------------------------------------
            try:
                cols = conn.execute(text('SHOW COLUMNS FROM ajuda')).fetchall()
                existing = {row[0] for row in cols}
                desired = {
                    'tipo_denuncia': "VARCHAR(80) NOT NULL DEFAULT 'Animal doméstico'",
                    'nivel_urgencia': "VARCHAR(80) NOT NULL DEFAULT 'Não informado'",
                    'situacao_ocorrencia': "VARCHAR(40) NOT NULL DEFAULT 'relato_passado'",
                }
                for column, definition in desired.items():
                    if column not in existing:
                        conn.execute(text(f'ALTER TABLE ajuda ADD COLUMN {column} {definition}'))
                # Keep unrecognized legacy columns intact; this migration is additive.
            except Exception as exc:
                print(f'Alerta de schema Ajuda: {exc}')

            # ---------------------------------------------------------------
            # 2. Migração da tabela noticias para BLOB
            # ---------------------------------------------------------------
            try:
                cols_not = conn.execute(text('SHOW COLUMNS FROM noticias')).fetchall()
                existing_not = {row[0] for row in cols_not}
                # Adiciona imagem_blob se não existir
                if 'imagem_blob' not in existing_not:
                    conn.execute(text('ALTER TABLE noticias ADD COLUMN imagem_blob LONGBLOB NULL'))
                # Adiciona imagem_mime se não existir
                if 'imagem_mime' not in existing_not:
                    conn.execute(text('ALTER TABLE noticias ADD COLUMN imagem_mime VARCHAR(100) NULL'))
                # Keep unrecognized legacy columns intact; this migration is additive.
            except Exception as exc:
                print(f'Alerta de schema Notícias: {exc}')

            # ---------------------------------------------------------------
            # 3. Seed das 12 notícias com imagens binárias
            # ---------------------------------------------------------------
            try:
                count = conn.execute(text('SELECT COUNT(*) FROM noticias')).scalar()
                if count == 0:
                    for item in SEED_NOTICIAS:
                        img_bytes, img_mime = _read_image(item['imagem'])
                        conn.execute(
                            text(
                                'INSERT INTO noticias (titulo, corpo, imagem_blob, imagem_mime, data_hora) '
                                'VALUES (:titulo, :corpo, :imagem_blob, :imagem_mime, :data_hora)'
                            ),
                            {
                                'titulo': item['titulo'],
                                'corpo': item['corpo'],
                                'imagem_blob': img_bytes,
                                'imagem_mime': img_mime,
                                'data_hora': item['data_hora'],
                            }
                        )
                    print(f'Seed: {len(SEED_NOTICIAS)} notícias inseridas com imagens binárias.')
            except Exception as exc:
                print(f'Alerta de seed Notícias: {exc}')

            # ---------------------------------------------------------------
            # 4. Migração de denúncias idempotentes e autoria de animais
            # ---------------------------------------------------------------
            try:
                cols_ajuda = conn.execute(text('SHOW COLUMNS FROM ajuda')).fetchall()
                existing_ajuda = {row[0] for row in cols_ajuda}
                if 'idempotency_key' not in existing_ajuda:
                    conn.execute(text(
                        'ALTER TABLE ajuda ADD COLUMN idempotency_key VARCHAR(36) NULL UNIQUE'
                    ))
            except Exception as exc:
                print(f'Alerta de schema Ajuda (idempotência): {exc}')

            try:
                cols_animais = conn.execute(text('SHOW COLUMNS FROM animais_perdidos')).fetchall()
                existing_animais = {row[0] for row in cols_animais}
                if 'usuario_id' not in existing_animais:
                    conn.execute(text(
                        'ALTER TABLE animais_perdidos ADD COLUMN usuario_id VARCHAR(64) NULL'
                    ))
                if 'ix_animais_perdidos_usuario_id' not in {
                    row[2] for row in conn.execute(text('SHOW INDEX FROM animais_perdidos')).fetchall()
                }:
                    conn.execute(text(
                        'CREATE INDEX ix_animais_perdidos_usuario_id ON animais_perdidos (usuario_id)'
                    ))
            except Exception as exc:
                print(f'Alerta de schema Animais Perdidos (proprietário): {exc}')
    except AnimalApprovalSchemaMigrationError:
        raise
    except Exception as exc:
        print(f'Alerta geral de migração: {exc}')

def init_db_schema(Base=None):
    """Prepara o schema ORM e aprovação antes das migrações secundárias."""
    try:
        if Base is None:
            from models import Base as BaseModel
            from models.animais_perdidos import AnimalPerdido
            BaseModel.metadata.create_all(bind=engine)
        else:
            Base.metadata.create_all(bind=engine)
    except Exception as exc:
        logger.exception('Falha ao preparar o schema ORM.')
        raise RuntimeError(
            'A aplicação não pode iniciar porque falhou a preparação do schema ORM.'
        ) from exc

    try:
        _run_animal_approval_schema_migration()
    except AnimalApprovalSchemaMigrationError as exc:
        logger.exception('A inicialização foi interrompida por falha na migração obrigatória de aprovação.')
        raise RuntimeError(
            'A aplicação não pode iniciar porque a migração obrigatória de aprovação falhou.'
        ) from exc

    try:
        ensure_ajuda_schema()
        print('Migração automática: Tabelas sincronizadas com sucesso.')
        print('Schema: modelo Animais Perdidos carregado.')
    except Exception as exc:
        print(f'Alerta de migração (inicialização rápida): {exc}')
        print(f'Alerta de schema Animais Perdidos: {exc}')


def test_mariadb():
    """Testa a conexão executando um comando SQL nativo via SQLAlchemy."""
    try:
        with engine.connect() as conn:
            conn.execute(text('SELECT 1'))
            return True, 'Conexão com Banco de Dados: OK'
    except OperationalError as exc:
        return False, f'Erro de conexão: {str(exc)}'


def detect_db_engine():
    """Detecta o tipo de banco a partir da versão do servidor."""
    try:
        with engine.connect() as conn:
            result = conn.execute(text('SELECT VERSION()'))
            version = result.scalar()

            if not version:
                return 'unknown', ''

            version_str = str(version)
            if 'MariaDB' in version_str:
                return 'mariadb', version_str
            if 'MySQL' in version_str:
                return 'mysql', version_str

            return 'unknown', version_str
    except Exception as exc:
        return 'unknown', str(exc)
