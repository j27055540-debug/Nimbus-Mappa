"""
Diagnóstico Agrícola - Botucatu/SP
Combina previsão meteorológica (Open-Meteo) com visualização espacial (Folium)
para gerar alertas sobre: umidade do solo, janela de plantio, correção de pH,
vento para pulverização, evapotranspiração, preparo do solo e colheita.

Versão para rodar como script .py no VS Code (não notebook).
Usa folium em vez de geemap/ipyleaflet, pois geemap depende de widgets
interativos que só funcionam dentro de um kernel Jupyter e, fora dele,
geram tanto o bloqueio de tiles do OpenStreetMap quanto erros de
TraitError ao trocar de basemap. O folium gera HTML puro e estático,
sem esses problemas, e usa direto o basemap do Esri (não o OSM).
"""

# pip install openmeteo-requests requests-cache retry-requests earthengine-api folium pandas

import math
import webbrowser
import ee
import folium
import openmeteo_requests
import requests_cache
from retry_requests import retry
import pandas as pd

# ==========================================
# 1. CONFIGURAÇÃO INICIAL
# ==========================================
# Autenticação do Earth Engine (opcional aqui - o mapa em si não depende
# mais de tiles do GEE, mas mantemos caso você expanda o script depois
# para usar imagens de satélite reais via ee.Image).
try:
    ee.Initialize(project='nimbus-mappa')
except Exception:
    try:
        ee.Authenticate()
        ee.Initialize(project='nimbus-mappa')
    except Exception as erro_ee:
        print(f"Aviso: não foi possível inicializar o Earth Engine ({erro_ee}). "
              f"Prosseguindo apenas com o mapa e a previsão meteorológica.")

cache_session = requests_cache.CachedSession('.cache', expire_after=3600)
retry_session = retry(cache_session, retries=5, backoff_factor=0.2)
openmeteo = openmeteo_requests.Client(session=retry_session)

# Coordenada de referência (Botucatu, SP)
lat, lon = -22.89, -48.44

# Data prevista de colheita (ajuste conforme necessário)
DIA_COLHEITA = "2026-09-05"

# ==========================================
# 2. BUSCAR DADOS DA OPEN-METEO (variáveis diárias)
# ==========================================
url = "https://api.open-meteo.com/v1/forecast"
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
    "timezone": "America/Sao_Paulo"
}
responses = openmeteo.weather_api(url, params=params)
response = responses[0]
daily = response.Daily()

fuso_horario = response.Timezone().decode('utf-8')

data_previsao = pd.date_range(
    start=pd.to_datetime(daily.Time(), unit="s", utc=True).tz_convert(fuso_horario),
    end=pd.to_datetime(daily.TimeEnd(), unit="s", utc=True).tz_convert(fuso_horario),
    freq=pd.to_timedelta(daily.Interval(), unit="s"),
    inclusive="left"
)

df_previsao = pd.DataFrame({
    "Chuva (mm)": daily.Variables(0).ValuesAsNumpy(),
    "Umidade_Solo (m3/m3)": daily.Variables(1).ValuesAsNumpy(),
    "Evapotranspiracao (mm)": daily.Variables(2).ValuesAsNumpy(),
    "Vento_Max (km/h)": daily.Variables(3).ValuesAsNumpy(),
    "Temp_Max (C)": daily.Variables(4).ValuesAsNumpy(),
    "Temp_Min (C)": daily.Variables(5).ValuesAsNumpy(),
}, index=data_previsao)

# ==========================================
# 3. FUNÇÕES DE DIAGNÓSTICO AGRÍCOLA
# ==========================================

def avaliar_umidade_solo(df):
    media = df["Umidade_Solo (m3/m3)"].mean()
    if media < 0.15:
        return f"⚠️ Solo tendendo a seco ({media:.2f} m³/m³) — irrigação recomendada."
    elif media > 0.35:
        return f"⚠️ Solo tendendo a encharcado ({media:.2f} m³/m³) — risco de compactação/erosão."
    return f"✅ Umidade do solo equilibrada ({media:.2f} m³/m³)."


def avaliar_janela_plantio(df, chuva_min=5, chuva_max=40):
    chuva_total = df["Chuva (mm)"].sum()
    if chuva_min <= chuva_total <= chuva_max:
        return f"✅ Janela favorável para plantio (chuva prevista: {chuva_total:.1f} mm)."
    elif chuva_total < chuva_min:
        return f"⚠️ Pouca chuva prevista ({chuva_total:.1f} mm) — pode faltar água para germinação."
    return f"⚠️ Chuva excessiva prevista ({chuva_total:.1f} mm) — risco de encharcamento na semeadura."


def avaliar_correcao_ph(df):
    dias_com_chuva = (df["Chuva (mm)"] > 1).sum()
    if dias_com_chuva >= len(df) * 0.4:
        return "✅ Período com chuva regular — bom momento para aplicar corretivo de pH (calagem)."
    return "⚠️ Poucos dias de chuva no período — corretivo pode não incorporar bem ao solo."


def avaliar_vento_pulverizacao(df, limite_kmh=15):
    dias_criticos = df[df["Vento_Max (km/h)"] > limite_kmh]
    if len(dias_criticos) == 0:
        return "✅ Ventos dentro do limite seguro para pulverização em todos os dias."
    dias = ", ".join(d.strftime("%d/%m") for d in dias_criticos.index)
    return f"⚠️ Evitar aplicação de fitossanitários nos dias: {dias} (vento acima de {limite_kmh} km/h — risco de deriva)."


def avaliar_evaporacao(df):
    media_et0 = df["Evapotranspiracao (mm)"].mean()
    if media_et0 > 5:
        return f"⚠️ Evapotranspiração alta ({media_et0:.1f} mm/dia) — perda de água elevada, considerar irrigação extra."
    return f"✅ Evapotranspiração moderada ({media_et0:.1f} mm/dia)."


def avaliar_colheita(df, dia_colheita):
    chuva_no_dia = df.loc[df.index.date == pd.to_datetime(dia_colheita).date(), "Chuva (mm)"].sum()
    if chuva_no_dia > 1:
        return f"⚠️ Previsão de {chuva_no_dia:.1f} mm de chuva no dia da colheita ({dia_colheita}) — não recomendado para grãos."
    return f"✅ Sem chuva prevista para o dia da colheita ({dia_colheita})."


def avaliar_preparo_solo(df, limite_mm=20):
    chuva_total = df["Chuva (mm)"].sum()
    if chuva_total > limite_mm:
        return f"⚠️ Chuva acumulada alta ({chuva_total:.1f} mm) — evitar preparo de solo, risco de erosão/perda de solo."
    return f"✅ Volume de chuva compatível com preparo de solo sem risco significativo de erosão."


# ==========================================
# 4. EXECUTAR DIAGNÓSTICOS E EXIBIR
# ==========================================
alertas = [
    avaliar_umidade_solo(df_previsao),
    avaliar_janela_plantio(df_previsao),
    avaliar_correcao_ph(df_previsao),
    avaliar_vento_pulverizacao(df_previsao),
    avaliar_evaporacao(df_previsao),
    avaliar_preparo_solo(df_previsao),
    avaliar_colheita(df_previsao, DIA_COLHEITA),
]

print("=== DIAGNÓSTICO AGRÍCOLA - BOTUCATU/SP ===\n")
for a in alertas:
    print(a)

print("\n=== TABELA DE DADOS DIÁRIOS ===")
print(df_previsao.round(2))

# ==========================================
# 5. MAPA (FOLIUM - basemap Esri, sem depender do OpenStreetMap)
# ==========================================
chuva_total_prevista = float(df_previsao["Chuva (mm)"].sum())

# tiles=None: não carrega nenhum basemap padrão (evita o OSM);
# adicionamos o Esri manualmente logo abaixo via TileLayer.
mapa = folium.Map(location=[lat, lon], zoom_start=10, tiles=None, control_scale=True)

folium.TileLayer(
    tiles="https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}",
    attr="Esri",
    name="Esri World Dark Gray",
    overlay=False,
    control=True,
).add_to(mapa)

# --- Marcador do local da previsão ---
folium.Marker(
    location=[lat, lon],
    popup="Local da Previsão",
    icon=folium.Icon(color="green"),
).add_to(mapa)

# --- Nuvem suave representando volume de chuva ---
lista_pontos = []
numero_de_lados = 40
raio_base = 0.06 + (chuva_total_prevista * 0.002)

for i in range(numero_de_lados):
    angulo = (i / numero_de_lados) * 2 * math.pi
    onda1 = math.sin(angulo * 4) * 0.15
    onda2 = math.cos(angulo * 16) * 0.05
    variacao_suave = 1.0 + onda1 + onda2

    lat_ponto = lat + (raio_base * math.sin(angulo) * variacao_suave)
    lon_ponto = lon + (raio_base * math.cos(angulo) * variacao_suave * 1.3)
    lista_pontos.append([lat_ponto, lon_ponto])  # folium usa [lat, lon]

lista_pontos.append(lista_pontos[0])

if chuva_total_prevista == 0:
    cor_camada = '#ffffff'
    opacidade_preenchimento = 0.0
elif chuva_total_prevista < 10:
    cor_camada = '#73afde'
    opacidade_preenchimento = 0.5
elif chuva_total_prevista < 30:
    cor_camada = '#2a75b3'
    opacidade_preenchimento = 0.5
elif chuva_total_prevista < 75:
    cor_camada = '#093b70'
    opacidade_preenchimento = 0.5
else:
    cor_camada = '#6a1b9a'
    opacidade_preenchimento = 0.5

folium.Polygon(
    locations=lista_pontos,
    color=cor_camada,
    weight=1,
    fill=True,
    fill_color=cor_camada,
    fill_opacity=opacidade_preenchimento,
    popup=f"Área de Chuva (Open-Meteo) — Total previsto: {chuva_total_prevista:.1f} mm",
).add_to(mapa)

# --- Legenda de chuva (HTML customizado) ---
legenda_html = f"""
<div style="
    position: fixed;
    bottom: 30px; left: 30px; z-index: 9999;
    background-color: white; padding: 10px 14px;
    border: 2px solid #444; border-radius: 6px;
    font-size: 13px; font-family: Arial, sans-serif;
    box-shadow: 2px 2px 6px rgba(0,0,0,0.3);
">
    <b>Previsão Total: {chuva_total_prevista:.1f} mm</b><br>
    <i style="background:#ffffff; border:1px solid #999; width:12px; height:12px; display:inline-block;"></i> Sem Chuva (0mm)<br>
    <i style="background:#73afde; width:12px; height:12px; display:inline-block;"></i> Chuvisco (&lt;10mm)<br>
    <i style="background:#2a75b3; width:12px; height:12px; display:inline-block;"></i> Chuva Moderada<br>
    <i style="background:#093b70; width:12px; height:12px; display:inline-block;"></i> Chuva Forte<br>
    <i style="background:#6a1b9a; width:12px; height:12px; display:inline-block;"></i> Tempestade (&gt;75mm)
</div>
"""
mapa.get_root().html.add_child(folium.Element(legenda_html))

# --- Painel de alertas agrícolas no próprio mapa ---
itens_alertas = "".join(f"<div style='margin-bottom:4px;'>{a}</div>" for a in alertas)
painel_alertas_html = f"""
<div style="
    position: fixed;
    top: 20px; right: 20px; z-index: 9999;
    background-color: white; padding: 12px 16px;
    border: 2px solid #444; border-radius: 6px;
    font-size: 13px; font-family: Arial, sans-serif;
    max-width: 340px;
    box-shadow: 2px 2px 6px rgba(0,0,0,0.3);
">
    <b>Diagnóstico Agrícola — Botucatu/SP</b><br><br>
    {itens_alertas}
</div>
"""
mapa.get_root().html.add_child(folium.Element(painel_alertas_html))

folium.LayerControl().add_to(mapa)

# ==========================================
# 6. SALVAR E ABRIR O MAPA
# ==========================================
caminho_mapa = "mapa_diagnostico_botucatu.html"
mapa.save(caminho_mapa)
print(f"\nMapa salvo em: {caminho_mapa}")

webbrowser.open(caminho_mapa)