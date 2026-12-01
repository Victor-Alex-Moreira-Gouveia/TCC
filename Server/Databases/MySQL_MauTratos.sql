CREATE DATABASE IF NOT EXISTS MausTratosDB;
USE MausTratosDB;

-- Tabela de usuários
CREATE TABLE usuarios (
    id INT AUTO_INCREMENT PRIMARY KEY,
    nome_usuario VARCHAR(100) NOT NULL,
    email VARCHAR(150) NOT NULL UNIQUE,
    senha VARCHAR(255) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Tabela Noticias
CREATE TABLE noticias (
    id INT AUTO_INCREMENT PRIMARY KEY,
    titulo VARCHAR(255) NOT NULL,
    corpo TEXT NOT NULL,
    imagem_blob LONGBLOB NULL,
    imagem_mime VARCHAR(100) NULL,
    data_hora DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Tabela Ajuda (Denúncias)
CREATE TABLE ajuda (
    id INT AUTO_INCREMENT PRIMARY KEY,
    titulo VARCHAR(255) NOT NULL,
    corpo TEXT NOT NULL,
    tipo_denuncia VARCHAR(80) NOT NULL DEFAULT 'Animal doméstico',
    nivel_urgencia VARCHAR(80) NOT NULL DEFAULT 'Não informado',
    situacao_ocorrencia VARCHAR(40) NOT NULL DEFAULT 'relato_passado',
    autor VARCHAR(150) NOT NULL DEFAULT 'anon',
    idempotency_key VARCHAR(36) NULL UNIQUE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Publicações de animais perdidos e encontrados, vinculadas ao usuário autor.
CREATE TABLE animais_perdidos (
    id INT AUTO_INCREMENT PRIMARY KEY,
    nome VARCHAR(120) NOT NULL,
    especie VARCHAR(40) NOT NULL,
    sexo VARCHAR(30) NOT NULL DEFAULT 'Não informado',
    descricao TEXT NOT NULL,
    `local` VARCHAR(255) NOT NULL,
    data_ocorrido DATE NOT NULL,
    contato VARCHAR(180) NOT NULL,
    imagem_blob LONGBLOB NULL,
    imagem_mime VARCHAR(100) NULL,
    status VARCHAR(30) NOT NULL DEFAULT 'Perdido',
    status_aprovacao VARCHAR(20) NOT NULL DEFAULT 'Pendente',
    autor VARCHAR(150) NOT NULL DEFAULT 'Visitante',
    usuario_id VARCHAR(64) NULL,
    criado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX ix_animais_perdidos_usuario_id (usuario_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Registro mínimo para reconhecer uma negação já decidida após excluir o anúncio.
CREATE TABLE animais_perdidos_negados (
    animal_id INT PRIMARY KEY
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Tabela de Comentários em Notícias
CREATE TABLE comentarios_noticias (
    id INT AUTO_INCREMENT PRIMARY KEY,
    noticia_id INT NOT NULL,
    usuario_id INT NOT NULL,
    autor_nome VARCHAR(150) NOT NULL,
    texto TEXT NOT NULL,
    data_criacao DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    data_atualizacao DATETIME DEFAULT NULL ON UPDATE CURRENT_TIMESTAMP,
    FOREIGN KEY (noticia_id) REFERENCES noticias(id) ON DELETE CASCADE,
    FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Tabela de Curtidas em Notícias (1 curtida por usuário por notícia)
CREATE TABLE curtidas_noticias (
    id INT AUTO_INCREMENT PRIMARY KEY,
    noticia_id INT NOT NULL,
    usuario_id INT NOT NULL,
    data_hora DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_noticia_usuario (noticia_id, usuario_id),
    FOREIGN KEY (noticia_id) REFERENCES noticias(id) ON DELETE CASCADE,
    FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- View de Monitoramento Administrativo do Banco de Dados
CREATE OR REPLACE VIEW vw_estatisticas_tabelas AS
SELECT 
    table_name AS tabela,
    engine AS motor_armazenamento,
    table_rows AS total_linhas_estimado,
    ROUND(data_length / 1024, 2) AS tamanho_dados_kb,
    ROUND(index_length / 1024, 2) AS tamanho_indices_kb,
    ROUND((data_length + index_length) / (1024 * 1024), 3) AS tamanho_total_mb,
    ROUND(data_free / 1024, 2) AS espaco_livre_kb,
    create_time AS data_criacao,
    update_time AS ultima_atualizacao
FROM 
    information_schema.TABLES
WHERE 
    table_schema = DATABASE()
    AND table_type = 'BASE TABLE'
ORDER BY 
    (data_length + index_length) DESC;
