"""
Nimbus Mappa - API de Diagnóstico Agrícola

Transforma o script original em uma API HTTP (JSON). O site (qualquer front-end)
só precisa chamar os endpoints; não há mais HTML gerado dentro do Python.

Endpoints:
  GET /api/lugares?q=botuc          -> sugestões de lugares com coordenadas (autocomplete)
  GET /api/diagnostico?lat=..&lon=.. -> alertas + dados diários + nuvem de chuva (GeoJSON)
  GET /api/diagnostico?local=Botucatu -> igual ao anterior, geocodificando o nome
  GET /docs                          -> documentação interativa (Swagger), gerada sozinha

Rodar:
  pip install -r requirements.txt
  uvicorn api:app --host 127.0.0.1 --port 8000 --reload
"""

import csv
import hashlib
import hmac
import io
import logging
import math
import os
import secrets
from datetime import date
from pathlib import Path
from typing import Optional

import openmeteo_requests
import pandas as pd
import requests_cache
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from retry_requests import retry

# Cadastro/login são opcionais: sem estas bibliotecas o resto do site funciona normalmente.
try:
    import pymysql
    import pymysql.cursors
except ImportError:
    pymysql = None
try:
    from starlette.middleware.sessions import SessionMiddleware
except ImportError:
    SessionMiddleware = None

# ==========================================
# 1. CONFIGURAÇÃO
# ==========================================
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"

# Cache em memória (1h) + tentativas automáticas em caso de falha de rede.
cache_session = requests_cache.CachedSession(backend="memory", expire_after=3600)
retry_session = retry(cache_session, retries=5, backoff_factor=0.2)
openmeteo = openmeteo_requests.Client(session=retry_session)

app = FastAPI(
    title="Nimbus Mappa - Diagnóstico Agrícola",
    version="1.0.0",
    description="Combina previsão meteorológica (Open-Meteo) com regras de diagnóstico agrícola.",
)
# CORS: permite o site chamar a API de outro endereço/porta.
# Em produção, troque "*" pelo endereço real do site (ex.: ["https://meusite.com"]).
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)
# Sessão de login (cookie assinado). Em produção, defina SESSION_SECRET e use HTTPS.
if SessionMiddleware is not None:
    app.add_middleware(
        SessionMiddleware,
        secret_key=os.getenv("SESSION_SECRET") or secrets.token_hex(32),
        same_site="lax",
        max_age=60 * 60 * 8,  # 8 horas
    )


# ==========================================
# 2. GEOCODIFICAÇÃO (nome do lugar -> coordenadas)
# ==========================================
def buscar_lugares(texto: str, limite: int = 5) -> list[dict]:
    # A API de geocodificação busca pelo nome da cidade; "Botucatu, SP" -> "Botucatu".
    nome = texto.split(",")[0].strip()
    if len(nome) < 2:
        return []

    resp = retry_session.get(
        GEOCODING_URL,
        params={"name": nome, "count": limite, "language": "pt", "format": "json"},
        timeout=10,
    )
    resp.raise_for_status()

    lugares = []
    for r in resp.json().get("results", []):
        partes = [r.get("name"), r.get("admin1"), r.get("country")]
        lugares.append({
            "nome": r.get("name"),
            "estado": r.get("admin1"),
            "pais": r.get("country"),
            "rotulo": ", ".join(p for p in partes if p),
            "latitude": r["latitude"],
            "longitude": r["longitude"],
        })
    return lugares


# ==========================================
# 3. PREVISÃO (Open-Meteo)
# ==========================================
def buscar_previsao(lat: float, lon: float, dias: int) -> pd.DataFrame:
    params = {
        "latitude": lat,
        "longitude": lon,
        "daily": [
            "precipitation_sum",
            "soil_moisture_0_to_7cm_mean",
            "et0_fao_evapotranspiration",
            "wind_speed_10m_max",
            "temperature_2m_max",
            "temperature_2m_min",
        ],
        "timezone": "auto",  # fuso do próprio local pesquisado
        "forecast_days": dias,
    }
    response = openmeteo.weather_api(FORECAST_URL, params=params)[0]
    daily = response.Daily()

    fuso = response.Timezone()
    if isinstance(fuso, bytes):
        fuso = fuso.decode("utf-8")

    datas = pd.date_range(
        start=pd.to_datetime(daily.Time(), unit="s", utc=True).tz_convert(fuso),
        end=pd.to_datetime(daily.TimeEnd(), unit="s", utc=True).tz_convert(fuso),
        freq=pd.to_timedelta(daily.Interval(), unit="s"),
        inclusive="left",
    )

    return pd.DataFrame({
        "chuva_mm": daily.Variables(0).ValuesAsNumpy(),
        "umidade_solo": daily.Variables(1).ValuesAsNumpy(),
        "evapotranspiracao_mm": daily.Variables(2).ValuesAsNumpy(),
        "vento_max_kmh": daily.Variables(3).ValuesAsNumpy(),
        "temp_max_c": daily.Variables(4).ValuesAsNumpy(),
        "temp_min_c": daily.Variables(5).ValuesAsNumpy(),
    }, index=datas)


# ==========================================
# 4. REGRAS DE DIAGNÓSTICO
# Cada regra devolve: {"codigo", "nivel" ("ok" | "atencao" | "info"), "mensagem"}
# ==========================================
def _alerta(codigo: str, nivel: str, mensagem: str) -> dict:
    return {"codigo": codigo, "nivel": nivel, "mensagem": mensagem}


def avaliar_umidade_solo(df):
    media = df["umidade_solo"].mean()
    if pd.isna(media):
        return _alerta("umidade_solo", "info", "Sem dados de umidade do solo para este local.")
    if media < 0.15:
        return _alerta("umidade_solo", "atencao", f"Solo tendendo a seco ({media:.2f} m³/m³) — irrigação recomendada.")
    if media > 0.35:
        return _alerta("umidade_solo", "atencao", f"Solo tendendo a encharcado ({media:.2f} m³/m³) — risco de compactação/erosão.")
    return _alerta("umidade_solo", "ok", f"Umidade do solo equilibrada ({media:.2f} m³/m³).")


def avaliar_janela_plantio(df, chuva_min=5, chuva_max=40):
    total = df["chuva_mm"].sum()
    if chuva_min <= total <= chuva_max:
        return _alerta("janela_plantio", "ok", f"Janela favorável para plantio (chuva prevista: {total:.1f} mm).")
    if total < chuva_min:
        return _alerta("janela_plantio", "atencao", f"Pouca chuva prevista ({total:.1f} mm) — pode faltar água para germinação.")
    return _alerta("janela_plantio", "atencao", f"Chuva excessiva prevista ({total:.1f} mm) — risco de encharcamento na semeadura.")


def avaliar_correcao_ph(df):
    dias_com_chuva = (df["chuva_mm"] > 1).sum()
    if dias_com_chuva >= len(df) * 0.4:
        return _alerta("correcao_ph", "ok", "Período com chuva regular — bom momento para aplicar corretivo de pH (calagem).")
    return _alerta("correcao_ph", "atencao", "Poucos dias de chuva no período — corretivo pode não incorporar bem ao solo.")


def avaliar_vento_pulverizacao(df, limite_kmh=15):
    criticos = df[df["vento_max_kmh"] > limite_kmh]
    if len(criticos) == 0:
        return _alerta("vento_pulverizacao", "ok", "Ventos dentro do limite seguro para pulverização em todos os dias.")
    dias = ", ".join(d.strftime("%d/%m") for d in criticos.index)
    return _alerta("vento_pulverizacao", "atencao",
                   f"Evitar aplicação de fitossanitários nos dias: {dias} (vento acima de {limite_kmh} km/h — risco de deriva).")


def avaliar_evaporacao(df):
    media = df["evapotranspiracao_mm"].mean()
    if pd.isna(media):
        return _alerta("evapotranspiracao", "info", "Sem dados de evapotranspiração para este local.")
    if media > 5:
        return _alerta("evapotranspiracao", "atencao", f"Evapotranspiração alta ({media:.1f} mm/dia) — perda de água elevada, considerar irrigação extra.")
    return _alerta("evapotranspiracao", "ok", f"Evapotranspiração moderada ({media:.1f} mm/dia).")


def avaliar_preparo_solo(df, limite_mm=20):
    total = df["chuva_mm"].sum()
    if total > limite_mm:
        return _alerta("preparo_solo", "atencao", f"Chuva acumulada alta ({total:.1f} mm) — evitar preparo de solo, risco de erosão/perda de solo.")
    return _alerta("preparo_solo", "ok", "Volume de chuva compatível com preparo de solo sem risco significativo de erosão.")


def avaliar_colheita(df, dia_colheita: date):
    datas = df.index.date
    if dia_colheita not in datas:
        return _alerta("colheita", "info",
                       f"A data de colheita ({dia_colheita:%d/%m/%Y}) está fora da previsão "
                       f"({datas[0]:%d/%m} a {datas[-1]:%d/%m}).")
    chuva = df.loc[datas == dia_colheita, "chuva_mm"].sum()
    if chuva > 1:
        return _alerta("colheita", "atencao", f"Previsão de {chuva:.1f} mm de chuva no dia da colheita ({dia_colheita:%d/%m/%Y}) — não recomendado para grãos.")
    return _alerta("colheita", "ok", f"Sem chuva prevista para o dia da colheita ({dia_colheita:%d/%m/%Y}).")


# ==========================================
# 5. NUVEM DE CHUVA (GeoJSON, pronto para Leaflet/Mapbox/etc.)
# ==========================================
LEGENDA_CHUVA = [
    {"categoria": "sem_chuva",  "rotulo": "Sem chuva (0 mm)",     "cor": "#ffffff"},
    {"categoria": "chuvisco",   "rotulo": "Chuvisco (< 10 mm)",   "cor": "#73afde"},
    {"categoria": "moderada",   "rotulo": "Chuva moderada",       "cor": "#2a75b3"},
    {"categoria": "forte",      "rotulo": "Chuva forte",          "cor": "#093b70"},
    {"categoria": "tempestade", "rotulo": "Tempestade (> 75 mm)", "cor": "#6a1b9a"},
]


def categoria_chuva(total: float) -> tuple[str, str, float]:
    """Retorna (categoria, cor, opacidade) pelo total previsto no período."""
    if total == 0:
        return "sem_chuva", "#ffffff", 0.0
    if total < 10:
        return "chuvisco", "#73afde", 0.5
    if total < 30:
        return "moderada", "#2a75b3", 0.5
    if total < 75:
        return "forte", "#093b70", 0.5
    return "tempestade", "#6a1b9a", 0.5


def gerar_nuvem_geojson(lat: float, lon: float, total_mm: float) -> dict:
    lados = 40
    raio_base = 0.06 + total_mm * 0.002
    anel = []
    for i in range(lados):
        ang = (i / lados) * 2 * math.pi
        variacao = 1.0 + math.sin(ang * 4) * 0.15 + math.cos(ang * 16) * 0.05
        p_lat = lat + raio_base * math.sin(ang) * variacao
        p_lon = lon + raio_base * math.cos(ang) * variacao * 1.3
        anel.append([round(p_lon, 6), round(p_lat, 6)])  # GeoJSON usa [lon, lat]
    anel.append(anel[0])

    categoria, cor, opacidade = categoria_chuva(total_mm)
    return {
        "type": "Feature",
        "properties": {
            "total_mm": round(total_mm, 1),
            "categoria": categoria,
            "cor": cor,
            "opacidade": opacidade,
        },
        "geometry": {"type": "Polygon", "coordinates": [anel]},
    }


def _num(valor) -> Optional[float]:
    """NaN não existe em JSON: converte para None (null)."""
    return None if pd.isna(valor) else round(float(valor), 2)


# ==========================================
# 6. ENDPOINTS
# ==========================================
@app.get("/api/lugares", summary="Autocomplete: nome do lugar -> coordenadas")
def lugares(
    q: str = Query(..., min_length=2, description="Texto digitado pelo usuário"),
    limite: int = Query(5, ge=1, le=10),
):
    try:
        return {"consulta": q, "resultados": buscar_lugares(q, limite)}
    except Exception as erro:
        raise HTTPException(status_code=502, detail=f"Falha ao consultar geocodificação: {erro}")


@app.get("/api/diagnostico", summary="Diagnóstico agrícola para um local")
def diagnostico(
    lat: Optional[float] = Query(None, ge=-90, le=90),
    lon: Optional[float] = Query(None, ge=-180, le=180),
    local: Optional[str] = Query(None, min_length=2, description="Alternativa a lat/lon: nome do lugar"),
    dia_colheita: Optional[date] = Query(None, description="AAAA-MM-DD (opcional)"),
    dias: int = Query(7, ge=1, le=16, description="Dias de previsão"),
):
    nome = None
    if lat is None or lon is None:
        if not local:
            raise HTTPException(status_code=422, detail="Informe lat e lon, ou o parâmetro 'local'.")
        try:
            encontrados = buscar_lugares(local, 1)
        except Exception as erro:
            raise HTTPException(status_code=502, detail=f"Falha ao consultar geocodificação: {erro}")
        if not encontrados:
            raise HTTPException(status_code=404, detail=f"Local não encontrado: {local}")
        lat, lon, nome = encontrados[0]["latitude"], encontrados[0]["longitude"], encontrados[0]["rotulo"]

    try:
        df = buscar_previsao(lat, lon, dias)
    except Exception as erro:
        raise HTTPException(status_code=502, detail=f"Falha ao consultar a previsão: {erro}")

    alertas = [
        avaliar_umidade_solo(df),
        avaliar_janela_plantio(df),
        avaliar_correcao_ph(df),
        avaliar_vento_pulverizacao(df),
        avaliar_evaporacao(df),
        avaliar_preparo_solo(df),
    ]
    if dia_colheita:
        alertas.append(avaliar_colheita(df, dia_colheita))

    total_chuva = float(df["chuva_mm"].sum())

    dados_diarios = [
        {"data": data.strftime("%Y-%m-%d"), **{col: _num(linha[col]) for col in df.columns}}
        for data, linha in df.iterrows()
    ]

    return {
        "local": {"nome": nome, "latitude": lat, "longitude": lon},
        "periodo_dias": len(df),
        "chuva_total_mm": round(total_chuva, 1),
        "alertas": alertas,
        "dados_diarios": dados_diarios,
        "nuvem_chuva": gerar_nuvem_geojson(lat, lon, total_chuva),
        "legenda_chuva": LEGENDA_CHUVA,
    }


# ==========================================
# 7. EXPORTAÇÃO CSV (previsão diária de uma cidade)
# ==========================================
COLUNAS_CSV = [
    ("data", "Data"),
    ("chuva_mm", "Chuva (mm)"),
    ("umidade_solo", "Umidade do solo (m3/m3)"),
    ("evapotranspiracao_mm", "Evapotranspiração (mm)"),
    ("vento_max_kmh", "Vento máx (km/h)"),
    ("temp_max_c", "Temp máx (C)"),
    ("temp_min_c", "Temp mín (C)"),
]


def montar_csv(df: pd.DataFrame) -> bytes:
    """Gera o CSV: ';' como separador e ',' como decimal (padrão do Excel em português)."""
    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=";")
    escritor.writerow([rotulo for _, rotulo in COLUNAS_CSV])
    for data, linha in df.iterrows():
        valores = [data.strftime("%d/%m/%Y")]
        for coluna, _ in COLUNAS_CSV[1:]:
            numero = _num(linha[coluna])
            valores.append("" if numero is None else f"{numero:.2f}".replace(".", ","))
        escritor.writerow(valores)
    # BOM (\ufeff) faz o Excel mostrar os acentos corretamente.
    return ("\ufeff" + saida.getvalue()).encode("utf-8")


@app.get("/exportar", include_in_schema=False)
def exportar_csv(
    local: str = Query(..., min_length=2, description="Nome da cidade"),
    dias: int = Query(7, ge=1, le=16),
):
    try:
        encontrados = buscar_lugares(local, 1)
    except Exception as erro:
        raise HTTPException(status_code=502, detail=f"Falha ao consultar geocodificação: {erro}")
    if not encontrados:
        raise HTTPException(status_code=404, detail=f"Local não encontrado: {local}")

    try:
        df = buscar_previsao(encontrados[0]["latitude"], encontrados[0]["longitude"], dias)
    except Exception as erro:
        raise HTTPException(status_code=502, detail=f"Falha ao consultar a previsão: {erro}")

    return StreamingResponse(
        iter([montar_csv(df)]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="previsao.csv"'},
    )


# ==========================================
# 8. CADASTRO E LOGIN (MySQL)
# ==========================================
log = logging.getLogger("nimbus")


def conectar_banco():
    """Credenciais vêm de variáveis de ambiente (nunca escritas no código)."""
    return pymysql.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER", "root"),
        password=os.getenv("DB_PASSWORD", ""),
        database=os.getenv("DB_NAME", "sistema_agricola"),
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=5,
    )


def exigir_banco():
    """Responde 503 (em vez de derrubar o servidor) quando o MySQL ainda não está configurado."""
    if pymysql is None:
        raise HTTPException(
            status_code=503,
            detail="Cadastro e login ainda não estão disponíveis (banco de dados não configurado).",
        )


def gerar_hash(senha: str) -> str:
    """Hash da senha com scrypt + sal aleatório. Formato: scrypt$sal$hash."""
    sal = os.urandom(16)
    h = hashlib.scrypt(senha.encode("utf-8"), salt=sal, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${sal.hex()}${h.hex()}"


def conferir_senha(senha: str, guardado: str) -> bool:
    try:
        _, sal_hex, hash_hex = guardado.split("$")
        novo = hashlib.scrypt(senha.encode("utf-8"), salt=bytes.fromhex(sal_hex),
                              n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(novo, bytes.fromhex(hash_hex))
    except (ValueError, TypeError):
        return False


# Usado quando o e-mail não existe, para o login levar o mesmo tempo nos dois casos.
HASH_FALSO = gerar_hash("senha-falsa-apenas-para-igualar-o-tempo")

PADRAO_EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class DadosCadastro(BaseModel):
    nome: str = Field(min_length=2, max_length=100)
    email: str = Field(max_length=150, pattern=PADRAO_EMAIL)
    senha: str = Field(min_length=8, max_length=128)
    terms_accepted: bool = False


class DadosLogin(BaseModel):
    email: str = Field(max_length=150)
    senha: str = Field(max_length=128)


@app.post("/api/cadastro", status_code=201, summary="Cria uma conta")
def cadastrar(dados: DadosCadastro):
    exigir_banco()
    if not dados.terms_accepted:
        raise HTTPException(status_code=400, detail="É preciso aceitar os termos de uso.")
    email = dados.email.strip().lower()
    try:
        conexao = conectar_banco()
        try:
            with conexao.cursor() as cursor:
                # Consulta parametrizada (%s): protege contra injeção de SQL.
                # O perfil é sempre "usuario": nunca vem do navegador.
                cursor.execute(
                    "INSERT INTO USUARIO (nome, email, senha_hash, tipo_perfil) VALUES (%s, %s, %s, %s)",
                    (dados.nome.strip(), email, gerar_hash(dados.senha), "usuario"),
                )
            conexao.commit()
        finally:
            conexao.close()
    except pymysql.err.IntegrityError:
        raise HTTPException(status_code=409, detail="Este e-mail já está cadastrado.")
    except pymysql.MySQLError:
        log.exception("Falha ao cadastrar usuário")
        raise HTTPException(status_code=503, detail="Banco de dados indisponível.")
    return {"mensagem": "Cadastro realizado com sucesso."}


@app.post("/api/login", summary="Entra na conta")
def entrar(dados: DadosLogin, request: Request):
    exigir_banco()
    email = dados.email.strip().lower()
    try:
        conexao = conectar_banco()
        try:
            with conexao.cursor() as cursor:
                cursor.execute(
                    "SELECT id_usuario, nome, senha_hash FROM USUARIO WHERE email = %s", (email,)
                )
                usuario = cursor.fetchone()
        finally:
            conexao.close()
    except pymysql.MySQLError:
        log.exception("Falha ao consultar usuário")
        raise HTTPException(status_code=503, detail="Banco de dados indisponível.")

    senha_ok = conferir_senha(dados.senha, usuario["senha_hash"] if usuario else HASH_FALSO)
    if not usuario or not senha_ok:
        # Mesma mensagem para e-mail inexistente e senha errada.
        raise HTTPException(status_code=401, detail="E-mail ou senha incorretos.")

    if "session" in request.scope:  # só existe se o itsdangerous estiver instalado
        request.session.clear()
        request.session["id_usuario"] = usuario["id_usuario"]
        request.session["nome"] = usuario["nome"]
    return {"mensagem": "Login realizado com sucesso.", "nome": usuario["nome"]}


@app.get("/api/me", summary="Usuário logado")
def quem_sou_eu(request: Request):
    if "session" not in request.scope or "id_usuario" not in request.session:
        raise HTTPException(status_code=401, detail="Não autenticado.")
    return {"id": request.session["id_usuario"], "nome": request.session["nome"]}


@app.post("/api/logout", summary="Sai da conta")
def sair(request: Request):
    if "session" in request.scope:
        request.session.clear()
    return {"mensagem": "Sessão encerrada."}


# Serve tudo que estiver na pasta "static" (CSS, JS, imagens, fontes) em /static/...
PASTA = Path(__file__).parent
app.mount("/static", StaticFiles(directory=PASTA / "static"), name="static")


def achar_pagina(nome: str) -> Optional[Path]:
    """Procura nome.html na pasta principal e depois em static/ (sem diferenciar maiúsculas)."""
    for pasta in (PASTA, PASTA / "static"):
        for arquivo in pasta.glob("*.html"):
            if arquivo.name.lower() == f"{nome.lower()}.html":
                return arquivo
    return None


@app.get("/", include_in_schema=False)
def pagina_inicial():
    """Home: serve index.html se existir; senão, cai para o mapa."""
    arquivo = achar_pagina("index") or achar_pagina("mapa_certo")
    if arquivo is None:
        raise HTTPException(status_code=404, detail="Nenhuma página encontrada")
    return FileResponse(arquivo)


@app.get("/{pagina}.html", include_in_schema=False)
def paginas(pagina: str):
    """Serve index.html, mapa_certo.html, login.html, cadastro.html... da pasta principal ou de static/."""
    if not pagina.replace("_", "").replace("-", "").isalnum():
        raise HTTPException(status_code=404, detail="Página não encontrada")
    arquivo = achar_pagina(pagina)
    if arquivo is None:
        raise HTTPException(status_code=404, detail="Página não encontrada")
    return FileResponse(arquivo)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("api:app", host="127.0.0.1", port=8000, reload=True)