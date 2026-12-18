"""Memória persistente do MAX: guarda fatos, contatos favoritos de WhatsApp
e músicas/artistas favoritos do Spotify."""

import json
import re
import unicodedata
from datetime import datetime
from pathlib import Path

import planos

ARQUIVO_MEMORIA = Path(__file__).parent / "memorias.json"

CATEGORIAS_VALIDAS = (
    "contato_whatsapp",
    "musica_favorita",
    "preferencia",
    "pessoa",
    "rotina",
    "outro",
)


def _norm(texto):
    texto = unicodedata.normalize("NFKD", (texto or "").lower().strip())
    return "".join(c for c in texto if not unicodedata.combining(c))


class Memoria:
    def __init__(self, arquivo=ARQUIVO_MEMORIA):
        self.arquivo = Path(arquivo)
        self.fatos = []
        self._carregar()

    def _carregar(self):
        if not self.arquivo.exists():
            self.fatos = []
            return
        try:
            with open(self.arquivo, "r", encoding="utf-8") as f:
                dados = json.load(f)
            if isinstance(dados, list):
                self.fatos = dados
            elif isinstance(dados, dict):
                self.fatos = dados.get("fatos", [])
        except Exception:
            self.fatos = []

    def recarregar(self):
        self._carregar()

    def total(self) -> int:
        return len(self.fatos)

    def _salvar_disco(self):
        tmp = self.arquivo.with_suffix(".tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.fatos, f, ensure_ascii=False, indent=2)
            tmp.replace(self.arquivo)
        except OSError as erro:
            print(f"[memória] erro ao salvar memorias.json: {erro}")

    def _normalizar_categoria(self, categoria, conteudo):
        cat = _norm(categoria).replace(" ", "_")
        txt = _norm(conteudo)
        if cat in ("contato", "whatsapp", "contato_whatsapp", "telefone", "numero"):
            return "contato_whatsapp"
        if cat in ("musica", "spotify", "musica_favorita", "cancao", "playlist"):
            return "musica_favorita"
        if re.search(r"\b(\+?55\s*)?\(?\d{2}\)?\s*9?\d{4}[-\s]?\d{4}\b", conteudo):
            return "contato_whatsapp"
        if any(p in txt for p in ("musica favorita", "minha musica", "som favorito", "no spotify")):
            return "musica_favorita"
        return cat if cat in CATEGORIAS_VALIDAS else "outro"

    def salvar(self, categoria: str, conteudo: str) -> str:
        conteudo = (conteudo or "").strip()
        if not conteudo:
            return "Nada para guardar."

        cat = self._normalizar_categoria(categoria, conteudo)
        limite = planos.limite_memorias()
        if limite >= 0 and len(self.fatos) >= limite:
            return f"Você atingiu o limite de {limite} memórias do plano {planos.nome_curto()}."

        chave_nova = _norm(conteudo)
        for item in self.fatos:
            if _norm(item.get("conteudo", "")) == chave_nova:
                return f"Já tenho isso guardado: {conteudo}"
            if cat == "contato_whatsapp" and item.get("categoria") == "contato_whatsapp":
                nome_antigo = _norm(item.get("conteudo", "").split(":")[0].split("-")[0])
                nome_novo = _norm(conteudo.split(":")[0].split("-")[0])
                if nome_antigo and nome_antigo == nome_novo:
                    item["conteudo"] = conteudo
                    item["data"] = datetime.now().strftime("%d/%m/%Y")
                    self._salvar_disco()
                    return f"Contato favorito atualizado: {conteudo}"

        self.fatos.append(
            {
                "categoria": cat,
                "conteudo": conteudo,
                "data": datetime.now().strftime("%d/%m/%Y"),
            }
        )
        self._salvar_disco()

        if cat == "contato_whatsapp":
            return f"Contato favorito salvo: {conteudo}"
        if cat == "musica_favorita":
            return f"Música favorita guardada: {conteudo}"
        return f"Guardado na memória ({cat}): {conteudo}"

    def esquecer(self, trecho: str) -> str:
        alvo = _norm(trecho)
        if not alvo:
            return "Informe o que devo esquecer."
        antes = len(self.fatos)
        self.fatos = [
            f for f in self.fatos if alvo not in _norm(f.get("conteudo", ""))
        ]
        removidos = antes - len(self.fatos)
        if removidos:
            self._salvar_disco()
            return f"Esqueci {removidos} registro(s) relacionado(s) a '{trecho}'."
        return f"Não encontrei nada na memória com '{trecho}'."

    def buscar_contato(self, nome: str):
        alvo = _norm(nome)
        if not alvo:
            return None
        for f in reversed(self.fatos):
            if f.get("categoria") == "contato_whatsapp" and alvo in _norm(f.get("conteudo", "")):
                return f["conteudo"]
        return None

    def listar_musicas_favoritas(self):
        return [
            f["conteudo"]
            for f in self.fatos
            if f.get("categoria") == "musica_favorita"
        ]

    def como_texto(self) -> str:
        if not self.fatos:
            return "(nenhuma memória salva ainda)"

        contatos = [f["conteudo"] for f in self.fatos if f.get("categoria") == "contato_whatsapp"]
        musicas = [f["conteudo"] for f in self.fatos if f.get("categoria") == "musica_favorita"]
        outros = [
            f"[{f.get('categoria', 'outro')}] {f['conteudo']}"
            for f in self.fatos
            if f.get("categoria") not in ("contato_whatsapp", "musica_favorita")
        ]

        blocos = []
        if contatos:
            blocos.append("CONTATOS FAVORITOS (WHATSAPP):\n- " + "\n- ".join(contatos))
        if musicas:
            blocos.append("MÚSICAS FAVORITAS (SPOTIFY):\n- " + "\n- ".join(musicas))
        if outros:
            blocos.append("OUTRAS MEMÓRIAS:\n- " + "\n- ".join(outros))
        return "\n\n".join(blocos)


memoria = Memoria()