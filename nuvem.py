"""Nuvem do MAX: cliente mínimo do Supabase (REST) + sincronização com fallback local.

Não precisa de pacote extra (usa só a biblioteca padrão). Se SUPABASE_URL e SUPABASE_KEY
não estiverem no .env, o MAX funciona normalmente só com os arquivos locais.
Conflitos: a alteração mais recente vence (campo atualizado_em).
Offline: tudo continua sendo salvo localmente e é enviado quando a internet voltar.
"""

import getpass
import json
import os
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

TIMEOUT = 8              # segundos por requisição
INTERVALO = 60           # segundos entre sincronizações periódicas / novas tentativas offline
PAUSA_RECUSA = 600       # se o Supabase recusar (tabela/chave errada), espera isso antes de tentar de novo

CAMPOS_TAREFA = ("id", "titulo", "status", "lembrar_em", "criado_em",
                 "concluido_em", "atualizado_em", "removido")


# ---------- utilidades compartilhadas ----------
def agora_iso():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def ts(texto):
    """Converte um texto ISO em datetime (UTC). Valor inválido vira 1970 (sempre o mais antigo)."""
    try:
        d = datetime.fromisoformat(str(texto).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return datetime.fromtimestamp(0, timezone.utc)


def gravar_json(arquivo, dados):
    temporario = arquivo.with_suffix(".tmp")
    with open(temporario, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, indent=2)
    os.replace(temporario, arquivo)


def ler_json(arquivo, padrao):
    """Lê um JSON; se estiver corrompido, guarda uma cópia e devolve o padrão."""
    if not arquivo.exists():
        return padrao
    try:
        with open(arquivo, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        backup = arquivo.with_suffix(".corrompido.json")
        try:
            os.replace(arquivo, backup)
            print(f"[nuvem] {arquivo.name} ilegível, guardei uma cópia em {backup.name}")
        except OSError:
            pass
        return padrao


# ---------- cliente Supabase ----------
class NuvemIndisponivel(Exception):
    """Sem internet, timeout ou erro 5xx: vale tentar de novo mais tarde."""


class NuvemRecusou(Exception):
    """Erro 4xx (tabela inexistente, chave errada...): precisa de ajuste na configuração."""


class Nuvem:
    def __init__(self):
        self.url = (os.getenv("SUPABASE_URL") or "").strip().rstrip("/")
        self.chave = (os.getenv("SUPABASE_KEY") or "").strip()
        self.usuario = (os.getenv("USUARIO_ID") or "").strip() or getpass.getuser()
        self.ativa = bool(self.url and self.chave)

    def _pedir(self, metodo, tabela, params=None, corpo=None, prefer=None):
        consulta = ("?" + urllib.parse.urlencode(params)) if params else ""
        dados = json.dumps(corpo).encode("utf-8") if corpo is not None else None
        req = urllib.request.Request(f"{self.url}/rest/v1/{tabela}{consulta}", data=dados, method=metodo)
        req.add_header("apikey", self.chave)
        req.add_header("Authorization", f"Bearer {self.chave}")
        req.add_header("Content-Type", "application/json")
        if prefer:
            req.add_header("Prefer", prefer)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resposta:
                bruto = resposta.read().decode("utf-8")
                return json.loads(bruto) if bruto else None
        except urllib.error.HTTPError as erro:
            detalhe = erro.read().decode("utf-8", "replace")[:200]
            if erro.code >= 500 or erro.code == 429:
                raise NuvemIndisponivel(f"HTTP {erro.code}")
            raise NuvemRecusou(f"HTTP {erro.code}: {detalhe}")
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as erro:
            raise NuvemIndisponivel(str(erro) or type(erro).__name__)

    def selecionar(self, tabela):
        return self._pedir("GET", tabela, {"usuario_id": f"eq.{self.usuario}", "select": "*"}) or []

    def upsert(self, tabela, linhas, conflito):
        corpo = [dict(l, usuario_id=self.usuario) for l in linhas]
        self._pedir("POST", tabela, {"on_conflict": conflito}, corpo,
                    "resolution=merge-duplicates,return=minimal")


# ---------- sincronização ----------
def _mesclar(locais, remotas, chave):
    """Compara local x nuvem pelo atualizado_em. Devolve (o que atualizar aqui, o que enviar)."""
    L = {x[chave]: x for x in locais}
    R = {x[chave]: x for x in remotas}
    para_local, para_nuvem = [], []
    for k in L.keys() | R.keys():
        l, r = L.get(k), R.get(k)
        if r is None:
            para_nuvem.append(l)
        elif l is None:
            para_local.append(r)
        else:
            tl, tr = ts(l.get("atualizado_em")), ts(r.get("atualizado_em"))
            if tr > tl:
                para_local.append(r)
            elif tl > tr:
                para_nuvem.append(l)
    return para_local, para_nuvem


class Sincronizador:
    def __init__(self, nuvem, perfil, tarefas):
        self.nuvem = nuvem
        self.perfil = perfil
        self.tarefas = tarefas
        self.online = None                  # None = ainda não tentou
        self._evento = threading.Event()
        self._primeira = threading.Event()
        self._recusado_ate = 0.0
        self._rodando = False

    def iniciar(self):
        if self._rodando:
            return
        self._rodando = True
        if not self.nuvem.ativa:
            print("[nuvem] Supabase não configurado (.env): usando só o armazenamento local.")
            self._primeira.set()
            return
        threading.Thread(target=self._loop, daemon=True).start()
        self._evento.set()

    def pedir(self):
        """Chamado quando algo muda localmente: agenda um envio."""
        self._evento.set()

    def esperar_primeira(self, timeout=4.0):
        self._primeira.wait(timeout)

    def _loop(self):
        while True:
            self._evento.wait(timeout=INTERVALO)
            if self._primeira.is_set():
                time.sleep(1.0)             # junta várias alterações seguidas
            self._evento.clear()
            self._sincronizar()
            self._primeira.set()

    def _sincronizar(self):
        if time.time() < self._recusado_ate:
            return
        try:
            self._sync_tarefas()
            self._sync_perfil()
            if self.online is False:
                print("[nuvem] conexão restabelecida: dados sincronizados com o Supabase.")
            self.online = True
        except NuvemIndisponivel as erro:
            if self.online is not False:
                print(f"[nuvem] sem conexão com o Supabase, usando o armazenamento local ({erro}).")
            self.online = False
        except NuvemRecusou as erro:
            print(f"[nuvem] o Supabase recusou o pedido (confira as tabelas e a chave): {erro}")
            self._recusado_ate = time.time() + PAUSA_RECUSA
        except Exception:
            traceback.print_exc()

    def _sync_tarefas(self):
        remotas = self.nuvem.selecionar("tarefas")
        para_local, para_nuvem = _mesclar(self.tarefas.exportar(), remotas, "id")
        if para_local:
            self.tarefas.importar(para_local)
        if para_nuvem:
            self.nuvem.upsert("tarefas", [{k: x.get(k) for k in CAMPOS_TAREFA} for x in para_nuvem], "id")

    def _sync_perfil(self):
        remotas = self.nuvem.selecionar("perfis")
        local = self.perfil.exportar()
        if not remotas:
            if self.perfil.modificado():
                self.nuvem.upsert("perfis", [local], "usuario_id")
            return
        tl, tr = ts(local["atualizado_em"]), ts(remotas[0].get("atualizado_em"))
        if tr > tl:
            self.perfil.importar(remotas[0])
        elif tl > tr:
            self.nuvem.upsert("perfis", [local], "usuario_id")
