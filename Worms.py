import streamlit as st
import pandas as pd
import requests
import io
import time
from urllib.parse import quote

# ============================================================
# CONFIGURAÇÃO DA PÁGINA (precisa ser o primeiro comando st.)
# ============================================================

st.set_page_config(
    page_title="Consulta WoRMS",
    layout="wide"
)

# ============================================================
# CONFIGURAÇÕES
# ============================================================

WORMS_API = "https://www.marinespecies.org/rest"

WORMS_HEADERS = {
    "User-Agent": "TaxonomicSearchApp/1.0"
}

# Proxy da empresa: deixe None se a máquina acessa a internet direto.
# Exemplo: PROXY = "http://proxy.empresa.com.br:8080"
PROXY = None

PROXIES = {"http": PROXY, "https": PROXY} if PROXY else None

# NOVO: "ESPECIE PESQUISADA" e "STATUS" no início,
# para saber de qual nome veio cada linha (inclusive as vazias)
COLUNAS = [
    "ESPECIE PESQUISADA",
    "STATUS",
    "FAMILIA",
    "ESPECIE",
    "ORDEM",
    "TAXON",
    "REINO",
    "FILO",
    "CLASSE",
    "SUBCLASSE"
]

MAPA_RANKS = {
    "Kingdom": "REINO",
    "Phylum": "FILO",
    "Class": "CLASSE",
    "Subclass": "SUBCLASSE",
    "Order": "ORDEM",
    "Family": "FAMILIA",
    "Species": "ESPECIE"
}

STATUS_OK = ["Correspondência exata", "Sinônimo resolvido"]


# ============================================================
# CONSULTA API WORMS
# ============================================================

@st.cache_data(ttl=3600, show_spinner=False)
def worms_request(endpoint):

    url = f"{WORMS_API}/{endpoint}"

    # Tenta até 3 vezes antes de desistir.
    # Repete em caso de timeout ou de erro do servidor (500, 502, 503...).
    # timeout=(10, 60): 10 s para conectar, 60 s esperando a resposta
    TENTATIVAS = 3

    for tentativa in range(1, TENTATIVAS + 1):

        ultima = (tentativa == TENTATIVAS)

        try:
            response = requests.get(
                url,
                headers=WORMS_HEADERS,
                proxies=PROXIES,
                timeout=(10, 60)
            )
        except requests.exceptions.Timeout:
            if ultima:
                raise  # o erro aparece na tabela
            time.sleep(2 * tentativa)  # espera 2 s, depois 4 s
            continue

        # Erro 5xx = problema no servidor do WoRMS: espera e tenta de novo
        if response.status_code >= 500 and not ultima:
            time.sleep(2 * tentativa)
            continue

        break  # resposta recebida, sai do loop

    # 204 = WoRMS não encontrou nada
    if response.status_code == 204:
        return None

    response.raise_for_status()

    return response.json()


# ============================================================
# BUSCA EXATA DA ESPÉCIE
# ============================================================

def worms_buscar_especie(nome):

    endpoint = (
        f"AphiaRecordsByName/{quote(nome, safe='')}"
        "?like=false&marine_only=false"
    )

    dados = worms_request(endpoint)

    if not dados:
        return None, "Não encontrada"

    if isinstance(dados, dict):
        dados = [dados]

    # Somente correspondência literal do nome científico
    correspondencias = []
    for item in dados:
        nome_worms = item.get("scientificname") or ""
        if nome_worms.strip().casefold() == nome.casefold():
            correspondencias.append(item)

    if not correspondencias:
        return None, "Sem correspondência exata"

    # Prioriza registro aceito
    aceitos = []
    for item in correspondencias:
        if (item.get("status") or "").lower() == "accepted":
            aceitos.append(item)

    if len(aceitos) == 1:
        registro = aceitos[0]
    elif len(aceitos) > 1:
        return None, "Registro ambíguo"
    elif len(correspondencias) == 1:
        registro = correspondencias[0]
    else:
        return None, "Registro ambíguo"

    # Se já é aceito, terminou
    if (registro.get("status") or "").lower() == "accepted":
        return registro, "Correspondência exata"

    # Não aceito: busca o registro válido
    aphia_id = registro.get("AphiaID")
    valid_id = registro.get("valid_AphiaID")

    if not valid_id:
        return None, "Sinônimo sem registro válido"

    # Alguns status (ex.: "uncertain") apontam para si mesmos.
    # Nesse caso usamos o próprio registro, sem chamar a API de novo.
    if valid_id == aphia_id:
        return registro, f"Correspondência exata ({registro.get('status')})"

    registro_aceito = worms_request(f"AphiaRecordByAphiaID/{valid_id}")

    if not registro_aceito:
        return None, "Registro aceito indisponível"

    return registro_aceito, "Sinônimo resolvido"


# ============================================================
# RECUPERAR CLASSIFICAÇÃO HIERÁRQUICA
# ============================================================

def worms_classificacao(aphia_id):

    arvore = worms_request(
        f"AphiaClassificationByAphiaID/{aphia_id}"
    )

    classificacao = {}

    def percorrer(no):

        if not isinstance(no, dict):
            return

        rank = no.get("rank")
        nome = no.get("scientificname")

        if rank and nome:
            classificacao[rank] = nome

        filho = no.get("child")

        if isinstance(filho, dict):
            percorrer(filho)
        elif isinstance(filho, list):
            for item in filho:
                percorrer(item)

    if arvore:
        percorrer(arvore)

    return classificacao


# ============================================================
# PROCESSAR ESPÉCIE
# ============================================================

def linha_vazia(nome, status):
    """Cria uma linha só com o nome pesquisado e o status."""
    resultado = {coluna: None for coluna in COLUNAS}
    resultado["ESPECIE PESQUISADA"] = nome
    resultado["STATUS"] = status
    return resultado


def worms_processar(nome):

    registro, status = worms_buscar_especie(nome)

    resultado = linha_vazia(nome, status)

    if not registro:
        return resultado

    try:
        classificacao = worms_classificacao(registro.get("AphiaID"))

        for rank, coluna in MAPA_RANKS.items():
            resultado[coluna] = classificacao.get(rank)

    except requests.exceptions.RequestException:
        # PLANO B: o próprio registro já traz os níveis principais.
        # Só a SUBCLASSE não vem nele e fica vazia.
        resultado["REINO"] = registro.get("kingdom")
        resultado["FILO"] = registro.get("phylum")
        resultado["CLASSE"] = registro.get("class")
        resultado["ORDEM"] = registro.get("order")
        resultado["FAMILIA"] = registro.get("family")
        resultado["STATUS"] = status + " (sem subclasse: WoRMS instável)"

    # Nome aceito
    resultado["ESPECIE"] = registro.get("scientificname")

    # TAXON permanece vazio
    resultado["TAXON"] = None

    return resultado


# ============================================================
# INTERFACE DA PÁGINA
# ============================================================

st.title("Consulta taxonômica – WoRMS")

st.write(
    "Insira os nomes científicos para recuperar "
    "a classificação taxonômica do WoRMS. (um nome por linha)"
)

entrada = st.text_area(
    "Espécies para consulta",
    placeholder=(
        "Desmophyllum dianthus\n"
        "Lophelia pertusa\n"
        "Madrepora oculata"
    ),
    height=150
)

# " ".join(linha.split()) remove espaços duplos e tabs
# (comum ao colar do Excel): "Lophelia   pertusa" -> "Lophelia pertusa"
nomes = []
for linha in entrada.splitlines():
    nome = " ".join(linha.split())
    if nome and nome not in nomes:
        nomes.append(nome)

st.caption(f"{len(nomes)} espécies identificadas para consulta.")

if st.button(
    "Pesquisar no WoRMS",
    type="primary",
    disabled=not nomes
):

    resultados = []

    progresso = st.progress(0)
    status_texto = st.empty()

    for i, nome in enumerate(nomes):

        status_texto.write(
            f"Consultando {nome} ({i + 1}/{len(nomes)})"
        )

        try:
            resultado = worms_processar(nome)

        except requests.exceptions.RequestException as erro:
            resultado = linha_vazia(nome, f"Erro de conexão: {erro}")

        except Exception as erro:
            resultado = linha_vazia(nome, f"Erro: {erro}")

        resultados.append(resultado)

        progresso.progress((i + 1) / len(nomes))

        # Pausa curta para não sobrecarregar o servidor do WoRMS
        time.sleep(0.2)

    st.session_state["worms_df"] = pd.DataFrame(resultados, columns=COLUNAS)

    progresso.empty()
    status_texto.empty()


# ============================================================
# EXIBIÇÃO DOS RESULTADOS
# ============================================================

if "worms_df" in st.session_state:

    df = st.session_state["worms_df"]

    # Pendências agora saem da própria tabela, pela coluna STATUS
    ok = df["STATUS"].isin(STATUS_OK)
    df_pendencias = df.loc[~ok, ["ESPECIE PESQUISADA", "STATUS"]]

    st.divider()

    st.subheader("Resultados da consulta")

    c1, c2, c3 = st.columns(3)

    c1.metric("Espécies consultadas", len(df))
    c2.metric("Correspondências", int(ok.sum()))
    c3.metric("Pendências", len(df_pendencias))

    st.dataframe(df, use_container_width=True, hide_index=True)

    # ========================================================
    # DOWNLOAD CSV
    # ========================================================

    # CORREÇÃO: to_csv() sem caminho devolve texto e IGNORA o encoding.
    # O .encode("utf-8-sig") garante o BOM, para o Excel abrir
    # os acentos corretamente.
    csv = df.to_csv(index=False, sep=";").encode("utf-8-sig")

    # ========================================================
    # DOWNLOAD EXCEL
    # ========================================================

    excel_buffer = io.BytesIO()

    with pd.ExcelWriter(excel_buffer, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name="WoRMS", index=False)

    col1, col2 = st.columns(2)

    with col1:
        st.download_button(
            "Baixar CSV",
            data=csv,
            file_name="classificacao_WoRMS.csv",
            mime="text/csv",
            use_container_width=True
        )

    with col2:
        st.download_button(
            "Baixar Excel",
            data=excel_buffer.getvalue(),
            file_name="classificacao_WoRMS.xlsx",
            mime=(
                "application/vnd.openxmlformats-officedocument."
                "spreadsheetml.sheet"
            ),
            use_container_width=True
        )

    # ========================================================
    # PENDÊNCIAS
    # ========================================================

    if not df_pendencias.empty:

        st.divider()

        st.subheader("Espécies não identificadas")

        st.dataframe(df_pendencias, use_container_width=True, hide_index=True)