"""Perfil do usuário (perfil.json): nome, estilo de resposta, tópicos de interesse e conectores ativos.

Fica sempre salvo localmente; o nuvem.py sincroniza com o Supabase quando há internet.
"""

import copy
import threading
import unicodedata
from pathlib import Path

from nuvem import agora_iso, gravar_json, ler_json

ARQUIVO = Path(__file__).parent / "perfil.json"
EPOCA = "1970-01-01T00:00:00.000000+00:00"      # perfil ainda nunca alterado
MAX_TOPICOS = 20

ESTILOS = {
    "curto": "Responda em no máximo duas frases curtas.",
    "detalhado": "Explique com mais detalhes e exemplos, ainda em frases curtas e fáceis de ouvir.",
    "tecnico": "Use vocabulário técnico e preciso; o usuário prefere respostas técnicas.",
}
SINONIMOS = {"curta": "curto", "breve": "curto", "resumido": "curto", "resumida": "curto",
             "detalhada": "detalhado", "longo": "detalhado", "longa": "detalhado", "completo": "detalhado",
             "tecnica": "tecnico"}


def _norm(texto):
    t = unicodedata.normalize("NFKD", (texto or "").lower().strip())
    return "".join(c for c in t if not unicodedata.combining(c))


class Perfil:
    def __init__(self, arquivo=ARQUIVO):
        self.arquivo = Path(arquivo)
        self.ao_mudar = None              # chamado quando algo muda (dispara a sincronização)
        self._lock = threading.RLock()
        self.nome = ""
        self.estilo = "curto"
        self.topicos = []
        self.conectores = {}              # nome -> True/False
        self.atualizado_em = EPOCA
        self._carregar()

    # ---------- disco ----------
    def _carregar(self):
        dados = ler_json(self.arquivo, {})
        if isinstance(dados, dict):
            self._aplicar(dados)

    def _aplicar(self, d):
        self.nome = str(d.get("nome") or "").strip()[:60]
        estilo = _norm(str(d.get("estilo_resposta") or "curto"))
        estilo = SINONIMOS.get(estilo, estilo)
        self.estilo = estilo if estilo in ESTILOS else "curto"
        topicos = d.get("topicos") if isinstance(d.get("topicos"), list) else []
        self.topicos = [str(t).strip() for t in topicos if str(t).strip()][:MAX_TOPICOS]
        conectores = d.get("conectores") if isinstance(d.get("conectores"), dict) else {}
        self.conectores = {str(k): bool(v) for k, v in conectores.items()}
        self.atualizado_em = str(d.get("atualizado_em") or EPOCA)

    def _salvar(self):
        try:
            gravar_json(self.arquivo, self._dados())
        except OSError as erro:
            print(f"[perfil] não consegui salvar: {erro}")

    def _dados(self):
        return {"nome": self.nome, "estilo_resposta": self.estilo, "topicos": list(self.topicos),
                "conectores": dict(self.conectores), "atualizado_em": self.atualizado_em}

    def _mudou(self):
        self.atualizado_em = agora_iso()
        self._salvar()

    def _notificar(self):
        if self.ao_mudar:
            try:
                self.ao_mudar()
            except Exception as erro:
                print(f"[perfil] erro ao notificar: {erro}")

    # ---------- sincronização ----------
    def exportar(self):
        with self._lock:
            return copy.deepcopy(self._dados())

    def importar(self, remoto):
        """Aplica o perfil vindo da nuvem (já comparado por data). Não dispara novo envio."""
        with self._lock:
            self._aplicar(remoto)
            self._salvar()

    def modificado(self):
        return self.atualizado_em != EPOCA

    # ---------- uso ----------
    def atualizar(self, nome="", estilo="", topico="", remover_topico=""):
        feitos = []
        with self._lock:
            nome = (nome or "").strip()
            if nome:
                self.nome = nome[:60]
                feitos.append(f"vou te chamar de {self.nome}")
            if (estilo or "").strip():
                e = _norm(estilo)
                e = SINONIMOS.get(e, e)
                if e not in ESTILOS:
                    return "Estilo inválido. Use curto, detalhado ou técnico."
                self.estilo = e
                feitos.append(f"estilo de resposta {e}")
            topico = (topico or "").strip()
            if topico and _norm(topico) not in [_norm(t) for t in self.topicos]:
                if len(self.topicos) >= MAX_TOPICOS:
                    self.topicos.pop(0)
                self.topicos.append(topico)
                feitos.append(f"interesse em {topico}")
            alvo = _norm(remover_topico)
            if alvo:
                antes = len(self.topicos)
                self.topicos = [t for t in self.topicos if alvo not in _norm(t)]
                if len(self.topicos) < antes:
                    feitos.append(f"removi o interesse em {remover_topico.strip()}")
            if not feitos:
                return "Nada novo para guardar no perfil."
            self._mudou()
        self._notificar()
        return "Perfil atualizado: " + "; ".join(feitos) + "."

    def definir_conector(self, conector, ativo=True):
        chave = _norm(conector).replace(" ", "_")
        if not chave:
            return "Diga qual conector."
        with self._lock:
            if self.conectores.get(chave) == bool(ativo):
                return f"O conector {chave} já estava {'ativo' if ativo else 'desativado'}."
            self.conectores[chave] = bool(ativo)
            self._mudou()
        self._notificar()
        return f"Conector {chave} {'ativado' if ativo else 'desativado'} no perfil."

    def como_texto(self):
        with self._lock:
            ativos = [k for k, v in self.conectores.items() if v]
            return "\n".join([
                f"- Nome preferido: {self.nome or '(ainda não informado)'}",
                f"- Estilo de resposta: {self.estilo}. {ESTILOS[self.estilo]}",
                f"- Assuntos de interesse: {', '.join(self.topicos) or '(nenhum ainda)'}",
                f"- Conectores ativos: {', '.join(ativos) or '(nenhum)'}",
            ])


# instância única usada pelo programa inteiro
perfil = Perfil()
