"""Cota mensal de requisições por usuário (SQLite em DATA_DIR/cotas.db).

Uma "requisição" é uma mensagem do usuário que chega ao cérebro do MAX (por voz ou digitada).
O contador zera sozinho a cada mês (fuso de Brasília). Se a IA falhar, a requisição é devolvida.

Variáveis de ambiente:
  LIMITE_MENSAL       padrão 60
  EMAILS_ILIMITADOS   e-mails sem limite (você, para testar)
  LIMITES_USUARIOS    limites individuais, ex.: ana@x.com:100,bia@y.com:30
"""

import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
    FUSO = ZoneInfo("America/Sao_Paulo")
except Exception:                                   # sem tzdata: Brasília é UTC-3 o ano todo
    FUSO = timezone(timedelta(hours=-3))

_trava = threading.Lock()
_con = None
_caminho_con = None


def _pasta_dados():
    return Path(os.getenv("DATA_DIR", "dados"))


def _conexao():
    global _con, _caminho_con
    caminho = _pasta_dados() / "cotas.db"
    if _con is None or _caminho_con != caminho:
        caminho.parent.mkdir(parents=True, exist_ok=True)
        _con = sqlite3.connect(str(caminho), check_same_thread=False)
        _con.execute("PRAGMA journal_mode=WAL")
        _con.execute("CREATE TABLE IF NOT EXISTS uso (uid TEXT NOT NULL, mes TEXT NOT NULL, "
                     "usadas INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (uid, mes))")
        _con.commit()
        _caminho_con = caminho
    return _con


def _lista(nome):
    return {e.strip().lower() for e in os.getenv(nome, "").replace(";", ",").split(",") if e.strip()}


def mes_atual():
    return datetime.now(FUSO).strftime("%Y-%m")


def renova_em():
    agora = datetime.now(FUSO)
    ano, mes = (agora.year + 1, 1) if agora.month == 12 else (agora.year, agora.month + 1)
    return f"01/{mes:02d}/{ano}"


def limite_de(email):
    """Limite mensal do e-mail (None = ilimitado)."""
    email = (email or "").strip().lower()
    if email in _lista("EMAILS_ILIMITADOS"):
        return None
    for item in os.getenv("LIMITES_USUARIOS", "").split(","):
        if ":" in item:
            em, _, valor = item.strip().rpartition(":")
            if em.strip().lower() == email and valor.strip().isdigit():
                return int(valor)
    try:
        return max(0, int(os.getenv("LIMITE_MENSAL", "60")))
    except ValueError:
        return 60


def _resumo(usadas, lim):
    return {"usadas": usadas, "limite": lim,
            "restantes": None if lim is None else max(0, lim - usadas), "renova": renova_em()}


def consultar(uid, email):
    with _trava:
        linha = _conexao().execute("SELECT usadas FROM uso WHERE uid=? AND mes=?", (uid, mes_atual())).fetchone()
    return _resumo(linha[0] if linha else 0, limite_de(email))


def reservar(uid, email):
    """Tenta gastar 1 requisição. Devolve (ok, resumo, mes_usado)."""
    lim, mes = limite_de(email), mes_atual()
    with _trava:
        c = _conexao()
        c.execute("INSERT OR IGNORE INTO uso (uid, mes, usadas) VALUES (?, ?, 0)", (uid, mes))
        if lim is None:
            c.execute("UPDATE uso SET usadas = usadas + 1 WHERE uid=? AND mes=?", (uid, mes))
            ok = True
        else:
            ok = c.execute("UPDATE uso SET usadas = usadas + 1 WHERE uid=? AND mes=? AND usadas < ?",
                           (uid, mes, lim)).rowcount == 1
        c.commit()
        usadas = c.execute("SELECT usadas FROM uso WHERE uid=? AND mes=?", (uid, mes)).fetchone()[0]
    return ok, _resumo(usadas, lim), mes


def devolver(uid, email, mes):
    with _trava:
        c = _conexao()
        c.execute("UPDATE uso SET usadas = MAX(usadas - 1, 0) WHERE uid=? AND mes=?", (uid, mes))
        c.commit()
    return consultar(uid, email)
