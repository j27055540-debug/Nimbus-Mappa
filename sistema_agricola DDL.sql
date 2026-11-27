CREATE DATABASE IF NOT EXISTS sistema_agricola;
USE sistema_agricola;

CREATE TABLE USUARIO (
    id_usuario INT AUTO_INCREMENT PRIMARY KEY,
    nome VARCHAR(100) NOT NULL,
    email VARCHAR(150) NOT NULL UNIQUE,
    senha_hash VARCHAR(255) NOT NULL,
    tipo_perfil VARCHAR(50),
    data_cadastro DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE PROPRIEDADE (
    id_propriedade INT AUTO_INCREMENT PRIMARY KEY,
    id_usuario INT NOT NULL,
    nome VARCHAR(150) NOT NULL,
    cidade VARCHAR(100),
    estado CHAR(2),
    area_total_ha DECIMAL(10,2),
    geolocalizacao VARCHAR(255),
    CONSTRAINT fk_propriedade_usuario
        FOREIGN KEY (id_usuario) REFERENCES USUARIO(id_usuario)
        ON DELETE RESTRICT ON UPDATE CASCADE
);

CREATE TABLE TALHAO (
    id_talhao INT AUTO_INCREMENT PRIMARY KEY,
    id_propriedade INT NOT NULL,
    nome_identificador VARCHAR(100) NOT NULL,
    tipo_cultura VARCHAR(100),
    area_ha DECIMAL(10,2),
    poligono_area TEXT,
    CONSTRAINT fk_talhao_propriedade
        FOREIGN KEY (id_propriedade) REFERENCES PROPRIEDADE(id_propriedade)
        ON DELETE CASCADE ON UPDATE CASCADE
);

CREATE TABLE SENSOR (
    id_sensor INT AUTO_INCREMENT PRIMARY KEY,
    id_talhao INT NOT NULL,
    codigo_hardware VARCHAR(100) NOT NULL UNIQUE,
    modelo VARCHAR(100),
    status VARCHAR(50) DEFAULT 'ativo',
    data_instalacao DATETIME DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_sensor_talhao
        FOREIGN KEY (id_talhao) REFERENCES TALHAO(id_talhao)
        ON DELETE CASCADE ON UPDATE CASCADE
);

CREATE TABLE LEITURA_SENSOR (
    id_leitura INT AUTO_INCREMENT PRIMARY KEY,
    id_sensor INT NOT NULL,
    data_hora DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    temperatura_ar DECIMAL(5,2),
    umidade_ar DECIMAL(5,2),
    umidade_solo DECIMAL(5,2),
    ph_solo DECIMAL(4,2),
    CONSTRAINT fk_leitura_sensor
        FOREIGN KEY (id_sensor) REFERENCES SENSOR(id_sensor)
        ON DELETE CASCADE ON UPDATE CASCADE,
    INDEX idx_sensor_data (id_sensor, data_hora)
);

CREATE TABLE ALERTA (
    id_alerta INT AUTO_INCREMENT PRIMARY KEY,
    id_sensor INT NOT NULL,
    data_hora DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    tipo_alerta VARCHAR(100),
    mensagem TEXT,
    status_leitura VARCHAR(50) DEFAULT 'pendente',
    CONSTRAINT fk_alerta_sensor
        FOREIGN KEY (id_sensor) REFERENCES SENSOR(id_sensor)
        ON DELETE CASCADE ON UPDATE CASCADE,
    INDEX idx_alerta_sensor_data (id_sensor, data_hora)
);

CREATE TABLE PREVISAO_TEMPO_CACHE (
    id_previsao INT AUTO_INCREMENT PRIMARY KEY,
    id_propriedade INT NOT NULL,
    data_hora_previsao DATETIME NOT NULL,
    temp_min DECIMAL(5,2),
    temp_max DECIMAL(5,2),
    probabilidade_chuva_pct DECIMAL(5,2),
    precipitacao_mm DECIMAL(8,2),
    fonte_dados VARCHAR(100),
    data_consulta DATETIME DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_previsao_propriedade
        FOREIGN KEY (id_propriedade) REFERENCES PROPRIEDADE(id_propriedade)
        ON DELETE CASCADE ON UPDATE CASCADE,
    INDEX idx_previsao_busca (id_propriedade, data_hora_previsao)
);