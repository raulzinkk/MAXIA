"""Conectores do MAX Web (um gerenciador por usuário): Spotify (API), Discord, Telegram, Notas e Webhook.

Os endereços são validados (só internet pública, sem redirecionamento) para que ninguém use o servidor
para alcançar redes internas.
"""

import json
import re
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote_plus

import seguranca

ORDEM = ["spotify", "discord", "telegram", "notion", "webhook"]

CATALOGO = {
    "spotify": {"nome": "Spotify", "rotulo": "Token de acesso do Spotify (opcional)",
                "descricao": "Toca músicas pela API (precisa do token e do Spotify aberto em algum aparelho). "
                             "Sem token, o MAX mostra um botão para abrir a busca no Spotify.",
                "placeholder": "Cole o token OAuth", "testar": False},
    "discord": {"nome": "Discord", "rotulo": "URL do Webhook do Discord",
                "descricao": "Envia mensagens para um canal.", "placeholder": "https://discord.com/api/webhooks/...",
                "testar": True},
    "telegram": {"nome": "Telegram", "rotulo": "TokenDoBot:ChatID",
                 "descricao": "Envia mensagens com o seu bot.", "placeholder": "123456:ABC-DEF:987654321",
                 "testar": True},
    "notion": {"nome": "Notas rápidas", "rotulo": "", "descricao": "Lista simples de anotações do MAX.",
               "placeholder": "", "testar": False},
    "webhook": {"nome": "Webhook / n8n", "rotulo": "URL do Webhook",
                "descricao": "Dispara automações (n8n, Make, Zapier) com JSON.",
                "placeholder": "https://seu-servidor/webhook/...", "testar": True},
}


def _norm(texto):
    t = unicodedata.normalize("NFKD", (texto or "").lower().strip())
    return "".join(c for c in t if not unicodedata.combining(c))


def normalizar_app(nome):
    mapa = {"spotify": "spotify", "musica": "spotify", "discord": "discord", "telegram": "telegram",
            "notion": "notion", "notas": "notion", "tarefas": "notion", "lista": "notion",
            "webhook": "webhook", "n8n": "webhook"}
    return mapa.get(_norm(nome))


def _limpar_consulta_musica(consulta):
    txt = (consulta or "").strip().strip("\"'")
    txt = re.sub(r"^(toca|toque|tocar|coloca|coloque|bota|bote|p[oõ]e|poe|reproduz[ai]?|ouvir|"
                 r"a\s+m[uú]sica|m[uú]sica|faixa|som|no\s+spotify)\b[\s:,-]*", "", txt, flags=re.I)
    txt = re.sub(r"\s+(no\s+spotify|por\s+favor|pra\s+mim)\s*$", "", txt, flags=re.I)
    return re.sub(r"\s+", " ", txt).strip()


class _SemRedirecionar(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_abridor = urllib.request.build_opener(_SemRedirecionar)


def _enviar_json(url, payload, cabecalhos=None, metodo="POST", timeout=10):
    if not seguranca.url_publica_segura(url):
        raise ValueError("endereço não permitido")
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method=metodo)
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "MAX-Assistant")
    for k, v in (cabecalhos or {}).items():
        req.add_header(k, v)
    with _abridor.open(req, timeout=timeout) as resp:
        bruto = resp.read().decode("utf-8", "replace")
    return json.loads(bruto) if bruto.strip().startswith(("{", "[")) else {}


class GerenciadorConectores:
    def __init__(self, arquivo):
        self.arquivo = Path(arquivo)
        self.ultimo_link = None               # (url, rotulo) para o site mostrar como botão
        self.estado = {"spotify": {"ativo": False, "valor": ""}, "discord": {"ativo": False, "valor": ""},
                       "telegram": {"ativo": False, "valor": ""},
                       "notion": {"ativo": True, "valor": "", "tarefas": []},
                       "webhook": {"ativo": False, "valor": ""}}
        try:
            dados = json.loads(self.arquivo.read_text(encoding="utf-8"))
            for k, v in (dados or {}).items():
                if k in self.estado and isinstance(v, dict):
                    self.estado[k].update(v)
        except Exception:
            pass

    def _salvar(self):
        tmp = self.arquivo.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(self.estado, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.arquivo)
        except OSError:
            pass

    def conectado(self, app):
        if app == "spotify":
            return True                       # sem token ainda abre o link de busca
        return bool(self.estado.get(app, {}).get("ativo"))

    def exige_confirmacao(self, app, acao):
        return app in ("discord", "telegram", "webhook")

    def publico(self):
        """Lista para a tela de Conectores (nunca devolve o segredo inteiro)."""
        saida = []
        for app in ORDEM:
            info, est = CATALOGO[app], self.estado[app]
            val = (est.get("valor") or "").strip()
            saida.append({"app": app, "nome": info["nome"], "descricao": info["descricao"],
                          "rotulo": info["rotulo"], "placeholder": info["placeholder"],
                          "testar": info["testar"], "ativo": bool(est.get("ativo")),
                          "tem_valor": bool(val), "resumo": (val[:14] + "…") if len(val) > 15 else val,
                          "pede_valor": bool(info["rotulo"])})
        return saida

    def conectar(self, app, valor=""):
        if app not in self.estado:
            return False, "Conector inválido."
        val = (valor or "").strip()[:600]
        if app == "discord" and not re.match(r"^https://(?:[\w-]+\.)?discord(?:app)?\.com/api/webhooks/", val):
            return False, "Informe a URL do webhook do Discord (https://discord.com/api/webhooks/...)."
        if app == "webhook" and (not val.startswith(("http://", "https://")) or not seguranca.url_publica_segura(val)):
            return False, "Informe uma URL pública válida (http:// ou https://)."
        if app == "telegram" and not re.match(r"^\d+:[\w-]+:-?\d+$", val):
            return False, "Formato esperado: TokenDoBot:ChatID (ex.: 123456:ABC-DEF:987654321)."
        self.estado[app]["ativo"] = True
        self.estado[app]["valor"] = val
        self._salvar()
        return True, f"{CATALOGO[app]['nome']} conectado!"

    def desconectar(self, app):
        if app not in self.estado:
            return "Conector inválido."
        self.estado[app]["ativo"] = app == "notion"
        self.estado[app]["valor"] = ""
        self._salvar()
        return f"{CATALOGO[app]['nome']} desconectado."

    def testar(self, app):
        try:
            if app == "discord":
                return self._enviar_discord("Teste de conexão do MAX.")
            if app == "telegram":
                return self._enviar_telegram("Teste de conexão do MAX.")
            if app == "webhook":
                return self._enviar_webhook("teste", "ping")
        except Exception as erro:
            return f"Falhou: {str(erro)[:120]}"
        return "Conector pronto."

    # ---------- Spotify ----------
    def _spotify(self, metodo, caminho, token, corpo=None):
        url = "https://api.spotify.com/v1" + caminho
        req = urllib.request.Request(url, data=json.dumps(corpo).encode() if corpo is not None else None,
                                     method=metodo)
        req.add_header("Authorization", f"Bearer {token}")
        req.add_header("Content-Type", "application/json")
        with _abridor.open(req, timeout=10) as resp:
            bruto = resp.read().decode("utf-8", "replace")
        return json.loads(bruto) if bruto else {}

    def _executar_spotify(self, acao, dados):
        ac = _norm(acao)
        token = (self.estado["spotify"].get("valor") or "").strip()
        consulta = _limpar_consulta_musica(dados or "")
        controles = {"pausar": ("PUT", "/me/player/pause"), "pause": ("PUT", "/me/player/pause"),
                     "parar": ("PUT", "/me/player/pause"), "continuar": ("PUT", "/me/player/play"),
                     "retomar": ("PUT", "/me/player/play"), "play": ("PUT", "/me/player/play"),
                     "proxima": ("POST", "/me/player/next"), "pular": ("POST", "/me/player/next"),
                     "next": ("POST", "/me/player/next"), "anterior": ("POST", "/me/player/previous"),
                     "voltar": ("POST", "/me/player/previous"), "prev": ("POST", "/me/player/previous")}
        if ac in controles:
            if not token:
                return "Para controlar a reprodução pelo site o Spotify precisa do token na aba Conectores."
            try:
                self._spotify(*controles[ac], token)
                return "Feito no Spotify."
            except urllib.error.HTTPError as erro:
                if erro.code == 404:
                    return "Não há nenhum Spotify aberto e ativo. Abra o Spotify em um aparelho e tente de novo."
                return f"O Spotify recusou o comando (HTTP {erro.code})."
        consulta = consulta or _limpar_consulta_musica(acao)
        if not consulta:
            self.ultimo_link = ("https://open.spotify.com", "Abrir o Spotify")
            return "Mostrei um botão para abrir o Spotify."
        if token:
            try:
                achado = self._spotify("GET", f"/search?q={quote_plus(consulta)}&type=track&limit=1&market=BR", token)
                itens = (achado.get("tracks") or {}).get("items") or []
                if itens:
                    faixa = itens[0]
                    self._spotify("PUT", "/me/player/play", token, {"uris": [faixa["uri"]]})
                    artistas = ", ".join(a.get("name", "") for a in faixa.get("artists", []))
                    return f"Tocando '{faixa.get('name', consulta)}' de {artistas} no Spotify."
            except urllib.error.HTTPError as erro:
                if erro.code == 401:
                    return "O token do Spotify expirou. Gere outro e cole na aba Conectores."
                if erro.code == 404:
                    return "Não há nenhum Spotify aberto e ativo. Abra o Spotify em um aparelho e tente de novo."
            except Exception:
                pass
        self.ultimo_link = (f"https://open.spotify.com/search/{quote_plus(consulta)}", f"Buscar '{consulta}' no Spotify")
        return f"Mostrei na tela um botão para buscar '{consulta}' no Spotify."

    # ---------- outros ----------
    def _enviar_discord(self, mensagem):
        url = (self.estado["discord"].get("valor") or "").strip()
        if not url:
            return "Webhook do Discord não configurado."
        _enviar_json(url, {"content": mensagem[:1900]})
        return "Mensagem enviada para o Discord."

    def _enviar_telegram(self, mensagem):
        bruto = (self.estado["telegram"].get("valor") or "").strip()
        if bruto.count(":") < 2:
            return "Telegram não configurado corretamente."
        token, chat = bruto.rsplit(":", 1)
        _enviar_json(f"https://api.telegram.org/bot{token}/sendMessage", {"chat_id": chat, "text": mensagem[:3900]})
        return "Mensagem enviada para o Telegram."

    def _executar_notion(self, acao, dados):
        lista = self.estado["notion"].setdefault("tarefas", [])
        if _norm(acao) in ("listar", "ver", "mostrar"):
            return "Notas salvas:\n" + "\n".join(f"- {t}" for t in lista[-15:]) if lista else "Suas notas estão vazias."
        item = (dados or acao or "").strip()[:300]
        if not item:
            return "Diga o que devo anotar."
        lista.append(item)
        del lista[:-200]
        self._salvar()
        return f"Anotado: {item}"

    def _enviar_webhook(self, acao, dados):
        url = (self.estado["webhook"].get("valor") or "").strip()
        if not url:
            return "URL do Webhook não configurada."
        _enviar_json(url, {"acao": acao, "dados": dados})
        return "Webhook disparado com sucesso."

    def executar(self, app, acao, dados=""):
        try:
            if app == "spotify":
                return self._executar_spotify(acao, dados)
            if app == "discord":
                return self._enviar_discord(dados or acao)
            if app == "telegram":
                return self._enviar_telegram(dados or acao)
            if app == "notion":
                return self._executar_notion(acao, dados)
            if app == "webhook":
                return self._enviar_webhook(acao, dados)
            return f"Conector '{app}' não suportado."
        except Exception as erro:
            return f"Erro no conector {app}: {str(erro)[:140]}"
