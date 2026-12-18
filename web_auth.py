"""Login restrito do MAX Web.

Só entra quem:
  1. tem conta criada por você no Supabase (Authentication > Users) e
  2. está na lista EMAILS_PERMITIDOS do servidor.
Não existe cadastro público. O Supabase confere a senha; o servidor emite um token assinado (HMAC)
e confere a lista de permitidos a CADA uso do token (tirar o e-mail da lista e reiniciar bloqueia na hora).
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

SESSAO_DIAS = int(os.getenv("SESSAO_DIAS", "7"))
MSG_CREDENCIAIS = "E-mail ou senha incorretos."
MAX_FALHAS, JANELA_FALHAS = 5, 600          # 5 erros em 10 minutos bloqueiam

_segredo_cache = None
_falhas = {}
_trava = threading.Lock()


class ErroLogin(Exception):
    def __init__(self, codigo, mensagem):
        super().__init__(mensagem)
        self.codigo, self.mensagem = codigo, mensagem


# ---------- segredo e lista de permitidos ----------
def _segredo():
    global _segredo_cache
    if _segredo_cache:
        return _segredo_cache
    bruto = os.getenv("MAX_SECRET", "").strip()
    if len(bruto) >= 32:
        _segredo_cache = bruto.encode()
        return _segredo_cache
    arq = Path(os.getenv("DATA_DIR", "dados")) / "secret.key"
    try:
        if arq.exists():
            _segredo_cache = arq.read_text(encoding="utf-8").strip().encode()
        else:
            arq.parent.mkdir(parents=True, exist_ok=True)
            arq.write_text(secrets.token_urlsafe(48), encoding="utf-8")
            try:
                os.chmod(arq, 0o600)
            except OSError:
                pass
            _segredo_cache = arq.read_text(encoding="utf-8").strip().encode()
    except OSError:
        _segredo_cache = secrets.token_urlsafe(48).encode()      # sem disco: sessões caem ao reiniciar
    return _segredo_cache


def emails_permitidos():
    bruto = os.getenv("EMAILS_PERMITIDOS", "").replace(";", ",").replace("\n", ",")
    return {e.strip().lower() for e in bruto.split(",") if e.strip()}


def email_permitido(email):
    return (email or "").strip().lower() in emails_permitidos()


# ---------- token ----------
def _b64(dados):
    return base64.urlsafe_b64encode(dados).rstrip(b"=").decode()


def _unb64(texto):
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


def criar_token(uid, email, nome):
    corpo = _b64(json.dumps({"uid": uid, "email": email, "nome": nome,
                             "exp": int(time.time()) + SESSAO_DIAS * 86400}, separators=(",", ":")).encode())
    assin = _b64(hmac.new(_segredo(), corpo.encode(), hashlib.sha256).digest())
    return f"{corpo}.{assin}"


def validar_token(token):
    """Devolve {'uid','email','nome'} ou None (assinatura, validade e lista de permitidos)."""
    try:
        corpo, assin = (token or "").split(".", 1)
        esperado = _b64(hmac.new(_segredo(), corpo.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(assin, esperado):
            return None
        dados = json.loads(_unb64(corpo))
        if int(dados.get("exp", 0)) < time.time():
            return None
        if not email_permitido(dados.get("email")):
            return None
        return {"uid": str(dados["uid"]), "email": dados["email"], "nome": dados.get("nome", "")}
    except Exception:
        return None


def token_do_cabecalho(valor):
    valor = (valor or "").strip()
    return valor[7:].strip() if valor.lower().startswith("bearer ") else ""


# ---------- limite de tentativas ----------
def _chaves(ip, email):
    return (("ip", ip or "?"), ("email", email))


def _bloqueado(ip, email):
    agora = time.time()
    with _trava:
        for chave in _chaves(ip, email):
            recentes = [t for t in _falhas.get(chave, []) if agora - t < JANELA_FALHAS]
            _falhas[chave] = recentes
            if len(recentes) >= MAX_FALHAS:
                return True
    return False


def _registrar_falha(ip, email):
    with _trava:
        for chave in _chaves(ip, email):
            _falhas.setdefault(chave, []).append(time.time())


def _limpar_falhas(ip, email):
    with _trava:
        _falhas.pop(("email", email), None)


# ---------- login (Supabase) ----------
def entrar(email, senha, ip=""):
    email = (email or "").strip().lower()[:200]
    senha = (senha or "")[:200]
    if not email or not senha:
        raise ErroLogin(400, "Digite e-mail e senha.")
    if _bloqueado(ip, email):
        raise ErroLogin(429, "Muitas tentativas. Aguarde alguns minutos e tente de novo.")
    if not email_permitido(email):
        _registrar_falha(ip, email)
        raise ErroLogin(401, MSG_CREDENCIAIS)

    url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    chave = os.getenv("SUPABASE_ANON_KEY", "").strip()
    if not url or not chave:
        raise ErroLogin(503, "O servidor ainda não está configurado para login (SUPABASE_URL / SUPABASE_ANON_KEY).")

    req = urllib.request.Request(
        f"{url}/auth/v1/token?grant_type=password",
        data=json.dumps({"email": email, "password": senha}).encode(), method="POST",
        headers={"apikey": chave, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            dados = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as erro:
        corpo = ""
        try:
            corpo = erro.read().decode("utf-8", "replace").lower()
        except Exception:
            pass
        if erro.code in (400, 401, 422):
            if "not confirmed" in corpo or "email_not_confirmed" in corpo:
                raise ErroLogin(403, "Conta ainda não confirmada. Peça ao administrador para confirmar o e-mail.")
            _registrar_falha(ip, email)
            raise ErroLogin(401, MSG_CREDENCIAIS)
        raise ErroLogin(503, "O serviço de login está indisponível agora. Tente de novo em instantes.")
    except Exception:
        raise ErroLogin(503, "Não consegui falar com o serviço de login agora. Tente de novo em instantes.")

    usuario = (dados or {}).get("user") or {}
    uid = str(usuario.get("id") or "")
    if not uid:
        raise ErroLogin(401, MSG_CREDENCIAIS)
    meta = usuario.get("user_metadata") or {}
    nome = str(meta.get("nome") or email.split("@")[0])[:60]
    _limpar_falhas(ip, email)
    return criar_token(uid, email, nome), {"uid": uid, "email": email, "nome": nome}
