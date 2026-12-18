"""Rodízio de IAs do MAX: Gemini, Groq e vários modelos do Hugging Face se revezam,
priorizando o modelo mais indicado para cada tipo de tarefa (código, pesquisa, geral).

Se uma IA ou modelo der erro, estourar a cota ou demorar mais que LLM_TIMEOUT segundos,
ele é pausado por um tempo e o próximo da fila responde. Quando a pausa acaba, volta
para a fila na ordem de preferência.
"""

import inspect
import json
import os
import re
import threading
import time
import typing
import urllib.error
import urllib.request

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
HF_URL_PADRAO = "https://router.huggingface.co/v1/chat/completions"
USER_AGENT = "MAX-Assistente/1.0"
PAUSA_PADRAO = 45               # segundos que um modelo fica de fora depois de uma falha
PAUSA_CHAVE_RUIM = 900          # chave recusada: não adianta insistir logo
MAX_RODADAS_FERRAMENTA = 4
NOMES = ("gemini", "groq", "huggingface")

HF_MODELOS_PADRAO = (
    "Qwen/Qwen3-Coder-30B-A3B-Instruct",
    "meta-llama/Llama-4-Maverick-17B-128E-Instruct",
)


class ProvedorIndisponivel(Exception):
    """A IA não pode responder agora (erro, cota, lentidão). O rodízio passa para a próxima."""

    def __init__(self, motivo, pausa=PAUSA_PADRAO):
        super().__init__(motivo)
        self.motivo = motivo
        self.pausa = pausa


class _ErroRequisicao(Exception):
    def __init__(self, codigo, corpo):
        super().__init__(f"HTTP {codigo}")
        self.codigo = codigo
        self.corpo = corpo


# ---------- configuração ----------
def groq_configurado():
    return bool(os.getenv("GROQ_API_KEY", "").strip())


def chave_hf():
    return (os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACE_API_KEY") or "").strip()


def hf_configurado():
    return bool(chave_hf())


def org_hf():
    return (os.getenv("HF_ORG") or "").strip()


def modelos_hf():
    """Lê todos os modelos configurados em HF_MODELS e HF_MODEL (separados por vírgula)."""
    bruto = ",".join(
        parte for parte in (os.getenv("HF_MODELS", ""), os.getenv("HF_MODEL", "")) if parte.strip()
    )
    lista = []
    for item in bruto.split(","):
        m = item.strip()
        if m and m not in lista:
            lista.append(m)
    return lista or list(HF_MODELOS_PADRAO)


def _pontuacao_modelo_hf(modelo: str, tarefa: str) -> int:
    """Pontua o modelo para a tarefa ('codigo', 'pesquisa', 'ferramentas', 'geral'). Maior = melhor."""
    low = modelo.lower()
    t = (tarefa or "geral").lower()
    if t == "codigo":
        if "coder" in low:
            return 100
        if "deepseek" in low or "qwen" in low:
            return 75
        return 40
    if t == "pesquisa":
        if "maverick" in low or "llama-4" in low or "llama4" in low:
            return 100
        if "deepseek" in low:
            return 85
        if "coder" in low:
            return 35
        return 60
    if t == "ferramentas":
        if "maverick" in low or "llama-4" in low or "llama4" in low:
            return 95
        if "coder" in low or "qwen" in low:
            return 80
        return 65
    # geral
    if "maverick" in low or "llama-4" in low or "llama4" in low:
        return 90
    if "coder" in low:
        return 70
    return 75


def modelos_hf_ordenados(tarefa: str = "geral"):
    """Devolve modelos HF ordenados pela aptidão à tarefa, mantendo livres antes dos pausados."""
    lista = modelos_hf()
    ordenados = sorted(lista, key=lambda m: (-_pontuacao_modelo_hf(m, tarefa), lista.index(m)))
    livres = [m for m in ordenados if not saude.pausado(f"hf:{m}")]
    pausados = [m for m in ordenados if saude.pausado(f"hf:{m}")]
    return livres + pausados


def modelo_hf(tarefa: str = "geral"):
    """Devolve o principal modelo HF indicado para a tarefa."""
    lista = modelos_hf_ordenados(tarefa)
    return lista[0] if lista else HF_MODELOS_PADRAO[0]


def url_hf():
    return (os.getenv("HF_URL") or HF_URL_PADRAO).strip()


def timeout_s():
    try:
        return max(3.0, float(os.getenv("LLM_TIMEOUT", "12")))
    except ValueError:
        return 12.0


def modelo_groq():
    return os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip() or "openai/gpt-oss-120b"


def ordem_configurada():
    bruto = os.getenv("LLM_ORDEM", "gemini,groq,huggingface")
    ordem = []
    for nome in (p.strip().lower() for p in bruto.split(",")):
        if nome in NOMES and nome not in ordem:
            ordem.append(nome)
    for nome in NOMES:                      # quem faltou na lista entra no fim
        if nome not in ordem:
            ordem.append(nome)
    return ordem


# ---------- saúde dos provedores e modelos ----------
class Saude:
    def __init__(self):
        self._lock = threading.Lock()
        self._pausado_ate = {}
        self._ultimo_motivo = {}

    def marcar_falha(self, nome, pausa=PAUSA_PADRAO, motivo=""):
        with self._lock:
            self._pausado_ate[nome] = time.time() + max(1.0, pausa)
            self._ultimo_motivo[nome] = motivo

    def marcar_ok(self, nome):
        with self._lock:
            self._pausado_ate.pop(nome, None)
            self._ultimo_motivo.pop(nome, None)

    def pausado(self, nome):
        with self._lock:
            return time.time() < self._pausado_ate.get(nome, 0.0)

    def motivo(self, nome):
        with self._lock:
            return self._ultimo_motivo.get(nome, "")


saude = Saude()


def provedores_ativos(gemini_ok=True, tarefa="geral"):
    """Ordem em que as IAs devem ser tentadas agora: as livres primeiro, as pausadas por último."""
    disponiveis = []
    for nome in ordem_configurada():
        if nome == "gemini" and gemini_ok:
            disponiveis.append(nome)
        elif nome == "groq" and groq_configurado():
            disponiveis.append(nome)
        elif nome == "huggingface" and hf_configurado():
            disponiveis.extend(["huggingface"] * len(modelos_hf()))

    livres, pausados = [], []
    hf_idx = 0
    lista_hf = modelos_hf_ordenados(tarefa)
    for nome in disponiveis:
        if nome == "huggingface":
            m = lista_hf[hf_idx % len(lista_hf)]
            hf_idx += 1
            esta_pausado = saude.pausado("huggingface") or saude.pausado(f"hf:{m}")
        else:
            esta_pausado = saude.pausado(nome)
        (pausados if esta_pausado else livres).append(nome)
    return livres + pausados


# ---------- ferramentas Python -> esquema OpenAI/Groq/HF ----------
_TIPOS = {str: "string", int: "integer", float: "number", bool: "boolean"}


def _ler_docstring(doc):
    descricao = doc.split("Args:")[0].strip()
    params = {}
    if "Args:" in doc:
        for linha in doc.split("Args:", 1)[1].splitlines():
            m = re.match(r"\s*(\w+)\s*:\s*(.+)", linha)
            if m:
                params[m.group(1)] = m.group(2).strip()
    return re.sub(r"\s+", " ", descricao), params


def esquema_ferramenta(funcao):
    assinatura = inspect.signature(funcao)
    try:
        dicas = typing.get_type_hints(funcao)
    except Exception:
        dicas = dict(getattr(funcao, "__annotations__", {}) or {})
    descricao, desc_params = _ler_docstring(inspect.getdoc(funcao) or "")
    props, obrigatorios = {}, []
    for nome, p in assinatura.parameters.items():
        if p.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        props[nome] = {"type": _TIPOS.get(dicas.get(nome, str), "string"),
                       "description": desc_params.get(nome, nome)}
        if p.default is inspect.Parameter.empty:
            obrigatorios.append(nome)
    return {"type": "function", "function": {
        "name": funcao.__name__,
        "description": (descricao or funcao.__name__)[:900],
        "parameters": {"type": "object", "properties": props, "required": obrigatorios},
    }}


# ---------- chamada HTTP compatível com OpenAI (Groq e Hugging Face) ----------
def _post_openai_compativel(url, chave, rotulo_provedor, payload, timeout, extra_headers=None):
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST")
    req.add_header("Authorization", f"Bearer {chave}")
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", USER_AGENT)
    for k, v in (extra_headers or {}).items():
        if v:
            req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as erro:
        try:
            corpo = erro.read().decode("utf-8", "replace")[:500]
        except Exception:
            corpo = ""
        if erro.code in (401, 403):
            raise ProvedorIndisponivel(f"chave de {rotulo_provedor} recusada", PAUSA_CHAVE_RUIM)
        if erro.code == 429:
            try:
                espera = float(erro.headers.get("retry-after", "") or 60)
            except ValueError:
                espera = 60.0
            raise ProvedorIndisponivel(f"limite de uso de {rotulo_provedor}", min(max(espera, 10.0), 300.0))
        if erro.code >= 500 or erro.code in (408, 503):
            raise ProvedorIndisponivel(f"servidor de {rotulo_provedor} instável (HTTP {erro.code})")
        raise _ErroRequisicao(erro.code, corpo)
    except (urllib.error.URLError, TimeoutError, OSError) as erro:
        raise ProvedorIndisponivel(f"{rotulo_provedor} sem resposta ({str(erro)[:60] or type(erro).__name__})")
    except ValueError:
        raise ProvedorIndisponivel(f"resposta inválida de {rotulo_provedor}")


def _post_groq(payload, timeout):
    chave = os.getenv("GROQ_API_KEY", "").strip()
    return _post_openai_compativel(GROQ_URL, chave, "Groq", payload, timeout)


def _post_hf(payload, timeout):
    headers = {"X-HF-Bill-To": org_hf()} if org_hf() else None
    return _post_openai_compativel(url_hf(), chave_hf(), "Hugging Face", payload, timeout, extra_headers=headers)


def _conversar_openai_compativel(
    provedor_nome,
    rotulo_provedor,
    modelo,
    post_fn,
    sistema,
    historico,
    texto,
    ferramentas=None,
    executar=None,
    max_tokens=200,
    ao_requisitar=None,
    timeout=None,
):
    timeout = timeout or timeout_s()
    oss = "gpt-oss" in modelo
    mensagens = [{"role": "system", "content": sistema}]
    for papel, conteudo in historico:
        if papel in ("user", "assistant") and conteudo:
            mensagens.append({"role": papel, "content": conteudo})
    mensagens.append({"role": "user", "content": texto})

    esquemas = [esquema_ferramenta(f) for f in (ferramentas or [])]
    com_ferramentas = bool(esquemas and executar)
    tokens = requisicoes = 0
    rodadas_ferramenta = 0
    repetiu_400 = False

    for _ in range(MAX_RODADAS_FERRAMENTA + 4):
        payload = {
            "model": modelo,
            "messages": mensagens,
            "temperature": 0.6,
            "max_tokens": int(max_tokens) + (400 if oss else 0),
        }
        if oss:
            payload["reasoning_effort"] = "low"
        if com_ferramentas:
            payload["tools"] = esquemas
            payload["tool_choice"] = "auto"
        if ao_requisitar:
            ao_requisitar()
        requisicoes += 1
        try:
            resp = post_fn(payload, timeout)
        except _ErroRequisicao as erro:
            if erro.codigo == 400 and com_ferramentas and not repetiu_400 and "tool" in erro.corpo.lower():
                repetiu_400 = True
                continue
            if erro.codigo == 400 and com_ferramentas:
                com_ferramentas = False
                continue
            raise ProvedorIndisponivel(f"{rotulo_provedor} recusou o pedido (HTTP {erro.codigo})", 20)

        tokens += int((resp.get("usage") or {}).get("total_tokens", 0) or 0)
        try:
            escolha = resp["choices"][0]
            msg = escolha["message"]
        except (KeyError, IndexError, TypeError):
            raise ProvedorIndisponivel(f"resposta vazia de {rotulo_provedor}", 20)

        chamadas = msg.get("tool_calls") or []
        if not chamadas:
            final = (msg.get("content") or "").strip()
            if not final:
                raise ProvedorIndisponivel(f"a {rotulo_provedor} não devolveu texto", 10)
            return final, tokens, requisicoes

        if rodadas_ferramenta >= MAX_RODADAS_FERRAMENTA:
            com_ferramentas = False
            mensagens.append({"role": "user", "content": "Responda agora ao usuário com o que já sabe."})
            continue
        rodadas_ferramenta += 1
        mensagens.append({"role": "assistant", "content": msg.get("content"), "tool_calls": chamadas})
        for c in chamadas:
            fn = c.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
                if not isinstance(args, dict):
                    args = {}
            except ValueError:
                args = {}
            try:
                resultado = executar(fn.get("name", ""), args)
            except Exception as erro:
                resultado = f"A ferramenta falhou ({type(erro).__name__}). Explique ao usuário e não invente o resultado."
            mensagens.append({
                "role": "tool",
                "tool_call_id": c.get("id", ""),
                "content": str(resultado)[:6000],
            })
    raise ProvedorIndisponivel(f"a {rotulo_provedor} não concluiu a resposta", 20)


def conversar_groq(sistema, historico, texto, ferramentas=None, executar=None,
                   max_tokens=200, ao_requisitar=None, timeout=None):
    """Uma conversa completa na Groq, com ferramentas."""
    if not groq_configurado():
        raise ProvedorIndisponivel("GROQ_API_KEY não configurada", PAUSA_CHAVE_RUIM)
    return _conversar_openai_compativel(
        "groq", "Groq", modelo_groq(), _post_groq,
        sistema, historico, texto,
        ferramentas=ferramentas, executar=executar,
        max_tokens=max_tokens, ao_requisitar=ao_requisitar, timeout=timeout,
    )


def conversar_huggingface(sistema, historico, texto, ferramentas=None, executar=None,
                          max_tokens=200, ao_requisitar=None, timeout=None, tarefa="geral"):
    """Escolhe o melhor modelo HF para a tarefa e faz fallback pelos demais se algum falhar."""
    if not hf_configurado():
        raise ProvedorIndisponivel("HF_TOKEN não configurada", PAUSA_CHAVE_RUIM)

    candidatos = modelos_hf_ordenados(tarefa)
    ultimo_erro = None

    for modelo in candidatos:
        chave_saude = f"hf:{modelo}"
        try:
            res = _conversar_openai_compativel(
                "huggingface", f"Hugging Face ({modelo})", modelo, _post_hf,
                sistema, historico, texto,
                ferramentas=ferramentas, executar=executar,
                max_tokens=max_tokens, ao_requisitar=ao_requisitar, timeout=timeout,
            )
            saude.marcar_ok(chave_saude)
            return res
        except ProvedorIndisponivel as erro:
            ultimo_erro = erro
            if "chave de Hugging Face recusada" in erro.motivo:
                raise
            saude.marcar_falha(chave_saude, erro.pausa, erro.motivo)
            print(f"[rodízio] modelo HF {modelo} falhou ({erro.motivo}); tentando próximo modelo HF...")

    if ultimo_erro is not None:
        raise ultimo_erro
    raise ProvedorIndisponivel("nenhum modelo da Hugging Face disponível", PAUSA_PADRAO)
