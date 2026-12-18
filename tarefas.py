"""Tarefas e lembretes do MAX (tarefas.json) com status 'pendente' ou 'concluido'.

Fica sempre salvo localmente; o nuvem.py sincroniza com o Supabase quando há internet.
Campos que começam com "_" (contagem de avisos) são só locais e nunca vão para a nuvem.
"""

import copy
import threading
import time
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from nuvem import CAMPOS_TAREFA, agora_iso, gravar_json, ler_json, ts

ARQUIVO = Path(__file__).parent / "tarefas.json"
STATUS = ("pendente", "concluido")
REAVISO_MIN = 15        # minutos até cobrar de novo um lembrete vencido
MAX_AVISOS = 3          # quantas vezes cobrar cada lembrete


def _norm(texto):
    t = unicodedata.normalize("NFKD", (texto or "").lower().strip())
    return "".join(c for c in t if not unicodedata.combining(c))


def _falado(iso):
    d = ts(iso).astimezone()
    hoje = datetime.now().astimezone().date()
    if d.date() == hoje:
        dia = "hoje"
    elif d.date() == hoje + timedelta(days=1):
        dia = "amanhã"
    else:
        dia = d.strftime("%d/%m")
    return f"{dia} às {d:%H:%M}"


def _interpretar_quando(texto):
    """Devolve (iso_utc ou None, mensagem_de_erro ou None). Aceita 'AAAA-MM-DD HH:MM' (horário local)."""
    texto = (texto or "").strip()
    if not texto:
        return None, None
    try:
        d = datetime.fromisoformat(texto)
    except ValueError:
        return None, "Não entendi o horário. Use o formato AAAA-MM-DD HH:MM."
    if len(texto) <= 10:
        d = d.replace(hour=9)                       # só data: lembra às 9h
    if d.tzinfo is None:
        d = d.astimezone()                          # sem fuso = horário do computador
    if d < datetime.now(timezone.utc) - timedelta(minutes=1):
        return None, "Esse horário já passou. Peça ao usuário outro horário."
    return d.astimezone(timezone.utc).isoformat(timespec="microseconds"), None


class Tarefas:
    def __init__(self, arquivo=ARQUIVO):
        self.arquivo = Path(arquivo)
        self.ao_mudar = None              # chamado quando algo muda (dispara a sincronização)
        self._lock = threading.RLock()
        self.itens = []
        dados = ler_json(self.arquivo, {})
        if isinstance(dados, dict) and isinstance(dados.get("tarefas"), list):
            self.itens = [i for i in (self._normalizar(x) for x in dados["tarefas"]) if i]

    # ---------- disco e sincronização ----------
    @staticmethod
    def _normalizar(r):
        if not isinstance(r, dict) or not r.get("id") or not str(r.get("titulo") or "").strip():
            return None
        item = {k: r.get(k) for k in CAMPOS_TAREFA}
        item["id"] = str(item["id"])
        item["titulo"] = str(item["titulo"]).strip()
        item["status"] = item["status"] if item["status"] in STATUS else "pendente"
        item["removido"] = bool(item["removido"])
        item["criado_em"] = item["criado_em"] or agora_iso()
        item["atualizado_em"] = item["atualizado_em"] or item["criado_em"]
        item["_avisos"] = int(r.get("_avisos") or 0)
        item["_ultimo_aviso"] = r.get("_ultimo_aviso")
        return item

    def _salvar(self):
        try:
            gravar_json(self.arquivo, {"tarefas": self.itens})
        except OSError as erro:
            print(f"[tarefas] não consegui salvar: {erro}")

    def _notificar(self):
        if self.ao_mudar:
            try:
                self.ao_mudar()
            except Exception as erro:
                print(f"[tarefas] erro ao notificar: {erro}")

    def exportar(self):
        with self._lock:
            return copy.deepcopy(self.itens)

    def importar(self, remotas):
        """Aplica linhas da nuvem mais novas que as locais. Não dispara novo envio."""
        with self._lock:
            por_id = {i["id"]: i for i in self.itens}
            for r in remotas:
                novo = self._normalizar(r)
                if not novo:
                    continue
                atual = por_id.get(novo["id"])
                if atual is None:
                    self.itens.append(novo)
                elif ts(novo["atualizado_em"]) > ts(atual["atualizado_em"]):
                    novo["_avisos"], novo["_ultimo_aviso"] = atual["_avisos"], atual["_ultimo_aviso"]
                    self.itens[self.itens.index(atual)] = novo
                else:
                    continue
                por_id[novo["id"]] = novo
            self._salvar()

    # ---------- consultas ----------
    def _ativas(self):
        return [i for i in self.itens if not i["removido"]]

    def _pendentes(self):
        pend = [i for i in self._ativas() if i["status"] == "pendente"]
        return sorted(pend, key=lambda i: (i["lembrar_em"] is None, i["lembrar_em"] or "", i["criado_em"]))

    @staticmethod
    def _vencida(item):
        return bool(item["lembrar_em"]) and ts(item["lembrar_em"]) <= datetime.now(timezone.utc)

    def _linha(self, item, mostrar_status=False):
        txt = f"- {item['titulo']}"
        if item["status"] == "concluido":
            return txt + " (concluída)"
        if item["lembrar_em"]:
            txt += f" ({_falado(item['lembrar_em'])})"
            if self._vencida(item):
                txt += " [ATRASADA]"
        return txt

    def listar(self, status="pendente"):
        s = _norm(status)
        with self._lock:
            if s.startswith("todas") or s.startswith("todos"):
                itens = self._pendentes() + [i for i in self._ativas() if i["status"] == "concluido"]
                vazio = "Não há tarefas na lista."
            elif s.startswith("conclu"):
                itens = [i for i in self._ativas() if i["status"] == "concluido"]
                vazio = "Nenhuma tarefa concluída ainda."
            else:
                itens = self._pendentes()
                vazio = "Nenhuma tarefa pendente."
            if not itens:
                return vazio
            linhas = [self._linha(i) for i in itens[:30]]
            if len(itens) > 30:
                linhas.append(f"... e mais {len(itens) - 30}.")
            return "\n".join(linhas)

    # ---------- alterações ----------
    def adicionar(self, titulo, quando=""):
        titulo = (titulo or "").strip()
        if not titulo:
            return "Diga qual é a tarefa."
        lembrar, erro = _interpretar_quando(quando)
        if erro:
            return erro
        with self._lock:
            for i in self._pendentes():
                if _norm(i["titulo"]) == _norm(titulo) and i["lembrar_em"] == lembrar:
                    return "Essa tarefa já está na lista."
            agora = agora_iso()
            self.itens.append({"id": str(uuid.uuid4()), "titulo": titulo, "status": "pendente",
                               "lembrar_em": lembrar, "criado_em": agora, "concluido_em": None,
                               "atualizado_em": agora, "removido": False,
                               "_avisos": 0, "_ultimo_aviso": None})
            self._salvar()
        self._notificar()
        return f"Anotado: {titulo}" + (f", para {_falado(lembrar)}." if lembrar else ".")

    def _achar(self, trecho, candidatos):
        alvo = _norm(trecho)
        if not alvo:
            return [], "Diga qual tarefa."
        achadas = [i for i in candidatos if alvo in _norm(i["titulo"])]
        exatas = [i for i in achadas if _norm(i["titulo"]) == alvo]
        if len(exatas) == 1:
            return exatas, None
        if not achadas:
            return [], "Não encontrei nenhuma tarefa com esse trecho."
        if len(achadas) > 1:
            nomes = "; ".join(i["titulo"] for i in achadas[:5])
            return [], f"Encontrei mais de uma: {nomes}. Diga qual delas."
        return achadas, None

    def concluir(self, trecho):
        with self._lock:
            achadas, erro = self._achar(trecho, self._pendentes())
            if erro:
                return erro
            item = achadas[0]
            item["status"] = "concluido"
            item["concluido_em"] = item["atualizado_em"] = agora_iso()
            self._salvar()
        self._notificar()
        return f"Marquei como concluída: {item['titulo']}."

    def remover(self, trecho):
        with self._lock:
            achadas, erro = self._achar(trecho, self._ativas())
            if erro:
                return erro
            item = achadas[0]
            item["removido"] = True
            item["atualizado_em"] = agora_iso()
            self._salvar()
        self._notificar()
        return f"Removi a tarefa: {item['titulo']}."

    # ---------- cobrança ----------
    def resumo_abertura(self):
        """Frase para falar quando o app abre (ou None se não há pendências)."""
        with self._lock:
            pend = self._pendentes()
            if not pend:
                return None
            atrasadas = [i for i in pend if self._vencida(i)]
            for i in atrasadas:                      # já avisadas agora: evita repetir logo em seguida
                i["_avisos"] += 1
                i["_ultimo_aviso"] = time.time()
            if atrasadas:
                self._salvar()
            n = len(pend)
            if n == 1:
                frase = f"Você tem uma tarefa pendente: {pend[0]['titulo']}."
            else:
                frase = f"Você tem {n} tarefas pendentes."
                destaque = atrasadas[:3] or pend[:3]
                frase += (" Atrasadas: " if atrasadas else " Por exemplo: ")
                frase += ", ".join(i["titulo"] for i in destaque) + "."
            if n > 3:
                frase += " Quer que eu liste todas?"
            return frase

    def lembretes_vencidos(self):
        """Frases para falar agora: lembretes que venceram (e são cobrados de novo, até MAX_AVISOS)."""
        avisos = []
        agora = time.time()
        with self._lock:
            for i in self._pendentes():
                if not self._vencida(i) or i["_avisos"] >= MAX_AVISOS:
                    continue
                ultimo = i["_ultimo_aviso"]
                if ultimo is not None and agora - float(ultimo) < REAVISO_MIN * 60:
                    continue
                avisos.append(f"Lembrete: {i['titulo']}." if i["_avisos"] == 0
                              else f"Só lembrando: {i['titulo']} ainda está pendente.")
                i["_avisos"] += 1
                i["_ultimo_aviso"] = agora
            if avisos:
                self._salvar()
        return avisos


# instância única usada pelo programa inteiro
tarefas = Tarefas()
