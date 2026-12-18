"""Contexto por usuário da versão web.

Cada pessoa logada tem o seu próprio Usuario (memória, perfil, tarefas, conectores, estado, WhatsApp,
cérebro). O módulo antigo usava objetos únicos (memoria, perfil, estado...); aqui esses nomes viram
"proxies" que sempre apontam para o usuário da requisição atual (contextvars), então o resto do código
quase não muda e uma pessoa nunca enxerga os dados de outra.
"""

import base64
import contextvars
import io
import os
import queue
import re
import threading
import time
import uuid
from pathlib import Path

from conectores import GerenciadorConectores
from memoria import Memoria
from perfil import Perfil
from tarefas import Tarefas

_atual = contextvars.ContextVar("max_usuario", default=None)


def definir(usuario):
    return _atual.set(usuario)


def resetar(token):
    _atual.reset(token)


def atual():
    u = _atual.get()
    if u is None:
        raise RuntimeError("nenhum usuário ativo neste contexto")
    return u


class Proxy:
    """Objeto que repassa tudo para algo calculado na hora (o usuário atual)."""

    def __init__(self, obter):
        object.__setattr__(self, "_obter", obter)

    def _alvo(self):
        try:
            return object.__getattribute__(self, "_obter")()
        except RuntimeError:
            raise AttributeError("sem usuário ativo")

    def __getattr__(self, nome):
        return getattr(self._alvo(), nome)

    def __setattr__(self, nome, valor):
        setattr(self._alvo(), nome, valor)

    def __bool__(self):
        return True


estado = Proxy(lambda: atual().estado)
memoria = Proxy(lambda: atual().memoria)
perfil = Proxy(lambda: atual().perfil)
tarefas = Proxy(lambda: atual().tarefas)


def pasta_dados():
    return Path(os.getenv("DATA_DIR", "dados"))


def jpeg_b64(imagem_bytes, qualidade=72, largura_max=1280):
    """Reduz qualquer imagem para JPEG e devolve em base64 (para mandar ao navegador)."""
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(imagem_bytes)).convert("RGB")
        if img.width > largura_max:
            img = img.resize((largura_max, int(img.height * largura_max / img.width)))
        saida = io.BytesIO()
        img.save(saida, "JPEG", quality=qualidade)
        return base64.b64encode(saida.getvalue()).decode("ascii")
    except Exception:
        return base64.b64encode(imagem_bytes).decode("ascii")


class EstadoWeb:
    """Substitui o Estado do desktop: em vez de a interface ler os campos, os eventos vão para o site."""

    def __init__(self, emitir):
        self._emitir = emitir
        self._texto = ""
        self._aba = ""
        self.humor_max = ""
        self.print_png = None
        self.print_titulo = ""
        self.clima_dados = None
        self.prog_historico = []
        self.prog_codigo_atual = ""
        self.prog_linguagem = "PYTHON"
        self.pomodoro_fim = 0.0
        self.pomodoro_titulo = ""
        # navegador do WhatsApp
        self.navegador_ativo = False
        self.navegador_frame = None
        self.navegador_versao = 0
        self.navegador_status = ""
        self.navegador_logado = False

    @property
    def texto(self):
        return self._texto

    @texto.setter
    def texto(self, valor):
        valor = str(valor or "")
        if valor != self._texto:
            self._texto = valor
            self._emitir({"tipo": "status", "texto": valor})

    @property
    def aba_solicitada(self):
        return self._aba

    @aba_solicitada.setter
    def aba_solicitada(self, valor):
        self._aba = valor or ""
        if self._aba:
            self._emitir({"tipo": "aba", "aba": self._aba})

    # ---- cards ----
    def mostrar_print(self, png, titulo="", url=""):
        self.print_png, self.print_titulo = png, titulo
        self._emitir({"tipo": "card", "kind": "print", "titulo": titulo, "url": url or "",
                      "img": jpeg_b64(png)})

    def limpar_print(self):
        self.print_png, self.print_titulo = None, ""
        self._emitir({"tipo": "card_fechar", "kind": "print"})

    def mostrar_clima(self, dados):
        self.clima_dados = dados
        limpo = {k: v for k, v in dados.items() if k not in ("mapa_png", "mapa_marcador")}
        if dados.get("mapa_png"):
            limpo["mapa_img"] = jpeg_b64(dados["mapa_png"], 80, 768)
        self._emitir({"tipo": "card", "kind": "clima", "dados": limpo})

    def limpar_clima(self):
        self.clima_dados = None
        self._emitir({"tipo": "card_fechar", "kind": "clima"})

    def abrir_link(self, url, rotulo="Abrir"):
        self._emitir({"tipo": "card", "kind": "link", "url": url, "rotulo": rotulo})

    def tocar_video(self, id_video, titulo=""):
        self._emitir({"tipo": "card", "kind": "youtube", "id": id_video, "titulo": titulo})

    def registrar_codigo(self, pedido, resposta, codigo, linguagem="PYTHON"):
        if pedido:
            self.prog_historico.append(("Você", pedido, "", ""))
        if resposta:
            self.prog_historico.append(("MAX", resposta, codigo, linguagem))
        if codigo:
            self.prog_codigo_atual = codigo
            self.prog_linguagem = (linguagem or "PYTHON").upper()
            self._emitir({"tipo": "codigo", "codigo": codigo, "linguagem": self.prog_linguagem})

    def iniciar_pomodoro(self, minutos, titulo="Foco"):
        mins = max(1, min(180, int(minutos or 25)))
        self.pomodoro_fim = time.time() + mins * 60
        self.pomodoro_titulo = (titulo or "Foco").strip()[:40]
        self._emitir({"tipo": "pomodoro", "fim": self.pomodoro_fim, "titulo": self.pomodoro_titulo})

    def parar_pomodoro(self):
        self.pomodoro_fim, self.pomodoro_titulo = 0.0, ""
        self._emitir({"tipo": "pomodoro", "fim": 0, "titulo": ""})


def _uid_seguro(uid):
    return re.sub(r"[^A-Za-z0-9_-]", "", str(uid or ""))[:40]


class Usuario:
    def __init__(self, uid, email, nome):
        self.uid = _uid_seguro(uid)
        if not self.uid:
            raise ValueError("uid inválido")
        self.email, self.nome = email, nome
        self.pasta = pasta_dados() / "usuarios" / self.uid
        self.pasta.mkdir(parents=True, exist_ok=True)
        self.eventos = queue.Queue(maxsize=600)
        self.estado = EstadoWeb(self.emitir)
        self.memoria = Memoria(self.pasta / "memorias.json")
        self.perfil = Perfil(self.pasta / "perfil.json")
        self.tarefas = Tarefas(self.pasta / "tarefas.json")
        self.conectores = GerenciadorConectores(self.pasta / "conectores.json")
        self.trava = threading.Lock()          # um pedido ao cérebro por vez
        self.conexoes = 0
        self.conexao_id = ""
        self.ultimo_acesso = time.time()
        self.execucoes = 0                     # ferramentas com efeito executadas (usado pelo cérebro)
        self.cache_consultas = {}
        self.falhas = {}
        self.confirmacoes = {}
        self.ultimo_upload = None              # Path do último arquivo anexado
        self.imagem_pendente = None            # PNG para o próximo pedido (visão)
        self.nota_anexo = ""
        self._cerebro = None
        self._wa = None
        self._trava_obj = threading.Lock()

    # ---- eventos para o site ----
    def emitir(self, evento):
        try:
            self.eventos.put_nowait(evento)
        except queue.Full:
            try:
                self.eventos.get_nowait()
                self.eventos.put_nowait(evento)
            except Exception:
                pass

    # ---- confirmação (substitui o "Posso enviar?" por voz do desktop) ----
    def pedir_confirmacao(self, pergunta, pendencia=""):
        cid = uuid.uuid4().hex[:8]
        evt = threading.Event()
        self.confirmacoes[cid] = [evt, False]
        self.emitir({"tipo": "confirmar", "id": cid, "pergunta": pergunta, "pendencia": pendencia})
        respondeu = evt.wait(90)
        resultado = self.confirmacoes.pop(cid, [None, False])[1]
        if not respondeu:
            self.emitir({"tipo": "confirmar_fim", "id": cid})
        return bool(respondeu and resultado)

    def responder_confirmacao(self, cid, ok):
        item = self.confirmacoes.get(cid)
        if item:
            item[1] = bool(ok)
            item[0].set()

    # ---- objetos preguiçosos ----
    def cerebro(self):
        with self._trava_obj:
            if self._cerebro is None:
                from cerebro import Cerebro
                self._cerebro = Cerebro(estado=self.estado)
            return self._cerebro

    def whatsapp(self):
        with self._trava_obj:
            if self._wa is None:
                from whatsapp_web import SessaoWhatsApp
                self._wa = SessaoWhatsApp(self)
            return self._wa

    def tem_whatsapp_ativo(self):
        return self._wa is not None and self._wa.motor_vivo()

    def fechar(self):
        wa = self._wa
        if wa is not None:
            try:
                wa.parar()
            except Exception:
                pass


# ---------- registro de usuários ativos ----------
_usuarios = {}
_trava = threading.Lock()


def obter(uid, email, nome):
    chave = _uid_seguro(uid)
    with _trava:
        u = _usuarios.get(chave)
        if u is None:
            u = Usuario(uid, email, nome)
            _usuarios[chave] = u
        u.email, u.nome = email, nome
        u.ultimo_acesso = time.time()
        return u


def limpar_ociosos(max_ocioso_s=1800):
    """Libera da memória quem está sem conexão há muito tempo (os dados ficam em disco)."""
    agora = time.time()
    saindo = []
    with _trava:
        for chave, u in list(_usuarios.items()):
            if u.conexoes == 0 and agora - u.ultimo_acesso > max_ocioso_s and not u.trava.locked():
                saindo.append(_usuarios.pop(chave))
    for u in saindo:
        u.fechar()
    return len(saindo)


def todos():
    with _trava:
        return list(_usuarios.values())
