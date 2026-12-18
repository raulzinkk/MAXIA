"""Planos do MAX: free, plus, premium e dev (conta de desenvolvedor ilimitada)."""

import os
import re
import threading
import unicodedata
from pathlib import Path

ARQUIVO = Path(__file__).parent / "plano.json"
PLANO_PADRAO = "dev"
ILIMITADO = -1

# Mude para True apenas quando quiser reativar planos, limites e bloqueios no futuro
MODO_RESTRICOES_ATIVO = False
EXIGIR_LOGIN = False

_EMAILS_ENV = {
    e.strip().lower()
    for e in os.getenv("DEV_EMAILS", "").split(",")
    if e.strip()
}
EMAILS_DEV = {
    "raul.gandolfi2010@gmail.com",
    "raulcasagrande2010@gmail.com",
} | _EMAILS_ENV

PLANOS = {
    "free": {
        "chave": "free",
        "nome": "MAX Free",
        "badge": "Para começar",
        "descricao": "Para experimentar o MAX no dia a dia com o essencial por voz.",
        "vantagens": [
            "Assistente por voz com vozes neurais",
            "Esfera 3D reativa à sua voz",
            "Comandos básicos e abertura de aplicativos",
            "Ideal para experimentar o MAX no dia a dia",
        ],
        "rpd": 15,
        "rpm": 5,
        "max_memorias": 15,
        "permite_links": False,
        "permite_programacao": False,
        "max_tokens_saida": 140,
        "max_tokens_conversa": 140,
        "cor": (130, 156, 190),
    },
    "plus": {
        "chave": "plus",
        "nome": "MAX Plus",
        "badge": "Mais popular",
        "descricao": "Mais interações, memória expandida e leitura de links/posts em tópicos.",
        "vantagens": [
            "Tudo do plano Free + 4x mais interações por dia",
            "Memória expandida para rotinas e preferências",
            "Pesquisas na web com print minimalista na tela",
            "Verificar links/posts e abrir chat lateral de tópicos",
        ],
        "rpd": 60,
        "rpm": 10,
        "max_memorias": 80,
        "permite_links": True,
        "permite_programacao": False,
        "max_tokens_saida": 260,
        "max_tokens_conversa": 220,
        "cor": (90, 200, 255),
    },
    "premium": {
        "chave": "premium",
        "nome": "MAX Premium",
        "badge": "Experiência completa",
        "descricao": "Memória ilimitada, verificação de links e Aba Parceiro de Programação.",
        "vantagens": [
            "Tudo do plano Plus + Memória permanente ilimitada",
            "Prioridade máxima de velocidade",
            "Chat lateral de tópicos e resumo de links/posts",
            "Aba exclusiva de Programação para criar e copiar códigos",
        ],
        "rpd": 200,
        "rpm": 15,
        "max_memorias": ILIMITADO,
        "permite_links": True,
        "permite_programacao": True,
        "max_tokens_saida": 800,
        "max_tokens_conversa": 260,
        "cor": (176, 140, 255),
    },
    "dev": {
        "chave": "dev",
        "nome": "MAX Dev · Infinito",
        "badge": "Desenvolvedor",
        "descricao": "Acesso irrestrito e uso infinito para desenvolvimento.",
        "vantagens": [
            "Requisições diárias e por minuto ilimitadas",
            "Memória permanente ilimitada",
            "Análise de links, posts e chat lateral de tópicos",
            "Aba completa de Programação ativa",
        ],
        "rpd": ILIMITADO,
        "rpm": ILIMITADO,
        "max_memorias": ILIMITADO,
        "permite_links": True,
        "permite_programacao": True,
        "max_tokens_saida": 4096,
        "max_tokens_conversa": 1024,
        "cor": (70, 235, 190),
    },
}

MSG_SO_PLUS = "A verificação de links e posts com resumo em tópicos está disponível a partir do plano MAX Plus."
MSG_SO_PREMIUM = "A aba Parceiro de Programação é um recurso exclusivo do plano MAX Premium."

_lock = threading.Lock()
_estado = {"chave": PLANO_PADRAO, "origem": "padrao"}
_ouvintes = []


def _restricoes_ativas() -> bool:
    return bool(MODO_RESTRICOES_ATIVO)


def _chave_valida(chave):
    c = str(chave or "").strip().lower()
    return c if c in PLANOS else None


def eh_email_dev(email):
    return str(email or "").strip().lower() in EMAILS_DEV


def _notificar():
    for funcao in list(_ouvintes):
        try:
            funcao(_estado["chave"])
        except Exception as erro:
            print(f"[planos] erro em ouvinte: {erro}")


def ao_mudar(funcao):
    _ouvintes.append(funcao)


def aplicar_plano_remoto(chave, email=""):
    if not _restricoes_ativas() or eh_email_dev(email):
        chave = "dev"
    chave = _chave_valida(chave) or PLANO_PADRAO
    with _lock:
        _estado["chave"], _estado["origem"] = chave, "remoto"
    _notificar()
    return True


def limpar_plano_remoto():
    padrao = PLANO_PADRAO if not _restricoes_ativas() else "free"
    with _lock:
        _estado["chave"], _estado["origem"] = padrao, "padrao"
    _notificar()


def plano_atual():
    if not _restricoes_ativas():
        return PLANOS["dev"]
    return PLANOS[_estado["chave"]]


def chave_atual():
    return "dev" if not _restricoes_ativas() else _estado["chave"]


def nome_curto():
    if not _restricoes_ativas() or _estado["chave"] == "dev":
        return "DEV ∞"
    return _estado["chave"].upper()


def limite_diario():
    return ILIMITADO if not _restricoes_ativas() else plano_atual()["rpd"]


def limite_rpm():
    return ILIMITADO if not _restricoes_ativas() else plano_atual()["rpm"]


def limite_memorias():
    return ILIMITADO if not _restricoes_ativas() else plano_atual()["max_memorias"]


def permite_links():
    return True if not _restricoes_ativas() else plano_atual()["permite_links"]


def permite_programacao():
    return True if not _restricoes_ativas() else plano_atual()["permite_programacao"]


def max_tokens_saida(modo_codigo=False):
    if not _restricoes_ativas():
        return 4096 if modo_codigo else 1024
    p = plano_atual()
    return p["max_tokens_saida"] if modo_codigo else p["max_tokens_conversa"]


def _norm(texto):
    t = unicodedata.normalize("NFKD", (texto or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


_VERBOS = re.compile(
    r"\b(cri\w*|escrev\w*|faz\w*|fac\w*|ger[ae]\w*|program\w*|corrij\w*|corrig\w*|"
    r"conserta\w*|arrum\w*|depur\w*|debug\w*|revis\w*|ajud\w*|otimiz\w*|implement\w*|"
    r"desenvolv\w*|adicion\w*|acrescent\w*|refator\w*|explic\w*|converta\w*|resolv\w*|mont[ae]\w*)"
)
_CODIGO = re.compile(
    r"\b(codigos?|scripts?|funcao|funcoes|algoritmos?|bugs?|python|javascript|typescript|"
    r"html|css|sql|luau|regex|backend|frontend|programacao|compilar|compilador)\b"
    r"|\bem lua\b|\blua (script|code|codigo)\b|\bscript (em|de) lua\b"
)
_MODO = re.compile(r"\b(modo|parceiro de|aba de) programacao\b")


def pede_codigo(texto):
    t = _norm(texto)
    if _MODO.search(t):
        return True
    return bool(_CODIGO.search(t) and _VERBOS.search(t))