"""Estado compartilhado entre a interface (thread principal)
e o assistente (thread de trabalho).

Também guarda o contador local de consumo da API (uso_api.json)."""

import json
import os
import threading
import time
from collections import deque
from datetime import date
from pathlib import Path

import planos

ARQUIVO_USO = Path(__file__).parent / "uso_api.json"


class UsoAPI:
    """Contador persistente de requisições e tokens do Gemini."""

    def __init__(self, arquivo=ARQUIVO_USO):
        self.arquivo = Path(arquivo)
        self._lock = threading.Lock()
        self._dados = {"data": str(date.today()), "rpd": 0, "tokens": 0}
        self._marcas = deque()
        self._carregar()

    def _carregar(self):
        if not self.arquivo.exists():
            return
        try:
            with open(self.arquivo, "r", encoding="utf-8") as f:
                d = json.load(f)
            if d.get("data") == str(date.today()):
                self._dados = {
                    "data": d["data"],
                    "rpd": max(0, int(d.get("rpd", 0))),
                    "tokens": max(0, int(d.get("tokens", 0))),
                }
            agora = time.time()
            marcas = sorted(float(x) for x in d.get("marcas", []))
            self._marcas = deque(m for m in marcas if 0 <= agora - m <= 60)
        except (json.JSONDecodeError, OSError, ValueError, TypeError, AttributeError):
            print("[uso] uso_api.json ilegível, começando do zero.")

    def _salvar(self):
        temporario = self.arquivo.with_suffix(".tmp")
        try:
            with open(temporario, "w", encoding="utf-8") as f:
                json.dump(
                    {**self._dados, "marcas": [round(m, 2) for m in self._marcas]},
                    f,
                    ensure_ascii=False,
                    indent=2,
                )
            os.replace(temporario, self.arquivo)
        except OSError as erro:
            print(f"[uso] não consegui salvar uso_api.json: {erro}")

    def _virar_dia(self):
        hoje = str(date.today())
        if self._dados["data"] != hoje:
            self._dados = {"data": hoje, "rpd": 0, "tokens": 0}

    def _podar_marcas(self, agora):
        while self._marcas and agora - self._marcas[0] > 60:
            self._marcas.popleft()

    def reservar(self, n=1):
        if n <= 0 or planos.limite_diario() < 0:      # conta ilimitada (dev) não marca uso
            return
        with self._lock:
            self._virar_dia()
            agora = time.time()
            self._podar_marcas(agora)
            self._dados["rpd"] += n
            for _ in range(n):
                self._marcas.append(agora)
            self._salvar()

    def somar_tokens(self, n):
        n = max(0, int(n or 0))
        if not n or planos.limite_diario() < 0:
            return
        with self._lock:
            self._virar_dia()
            self._dados["tokens"] += n
            self._salvar()

    def rpm(self):
        with self._lock:
            self._podar_marcas(time.time())
            return len(self._marcas)

    def rpd(self):
        with self._lock:
            self._virar_dia()
            return self._dados["rpd"]

    def tokens(self):
        with self._lock:
            self._virar_dia()
            return self._dados["tokens"]

    def fracao_diaria(self):
        lim = planos.limite_diario()
        return 0.0 if lim < 0 else self.rpd() / max(1, lim)

    def fracao_rpm(self):
        lim = planos.limite_rpm()
        return 0.0 if lim < 0 else self.rpm() / max(1, lim)

    def fracao(self):
        return max(self.fracao_diaria(), self.fracao_rpm())

    def espera_rpm(self, folga=0):
        lim = planos.limite_rpm()
        if lim < 0:
            return 0.0
        limite = max(1, lim)
        permitido = max(1, limite - folga)
        with self._lock:
            agora = time.time()
            self._podar_marcas(agora)
            n = len(self._marcas)
            if n < permitido:
                return 0.0
            return max(0.0, self._marcas[n - permitido] + 60 - agora + 0.05)


uso_api = UsoAPI()


class Legenda:
    def __init__(self):
        self.texto = ""
        self.inicio = 0.0
        self.fim = None

    def mostrar(self, texto):
        self.texto = texto
        self.inicio = time.time()
        self.fim = None

    def encerrar(self):
        if self.texto and self.fim is None:
            self.fim = time.time()

    def alfa(self):
        if not self.texto:
            return 0.0
        agora = time.time()
        entrada = min(1.0, (agora - self.inicio) / 0.25)
        if self.fim is None:
            return entrada
        saida = 1.0 - max(0.0, agora - self.fim - 2.5) / 0.8
        return max(0.0, min(entrada, saida))


class Estado:
    def __init__(self):
        self.texto = "Clique para falar"
        self.nivel = 0.0
        self.pontos_memoria = 0
        self.rodando = True
        self.falando = False
        self.escuta_ativa = False
        self.silencio_prog = 0.0       # 0 a 1: quanto da pausa final já passou (a esfera mostra um arco)
        self.autenticado = True

        self.leg_usuario = Legenda()
        self.leg_max = Legenda()

        self.print_png = None
        self.print_titulo = ""
        self.print_url = ""
        self.print_versao = 0

        self.webcam_ativa = False
        self.webcam_contagem = 0
        self.webcam_foto_png = None
        self.webcam_aguardando_decisao = False
        self.webcam_versao = 0

        self.navegador_ativo = False
        self.navegador_frame_png = None
        self.navegador_status = ""
        self.navegador_url = ""
        self.navegador_permissao_pendente = ""
        self.navegador_versao = 0
        self.navegador_titulo = "WhatsApp Web"
        self.navegador_expandido = False       # card pequeno (False) ou grande para interagir (True)
        self.navegador_logado = False          # WhatsApp conectado (sessão guardada)

        self.topicos_titulo = ""
        self.topicos_itens = []
        self.topicos_versao = 0

        self.clima_dados = None
        self.clima_versao = 0
        self.clima_ja_falou = False

        self.canvas_dados = None
        self.canvas_versao = 0

        self.contato_modal_aberto = False
        self.contato_nome_sugerido = ""
        self.contato_versao = 0

        self.aba_solicitada = ""
        self.comando_janela = ""
        self.em_segundo_plano = False
        self.pomodoro_fim = 0.0
        self.pomodoro_titulo = ""
        self.protocolo_modal_aberto = False
        self.protocolo_versao = 0

        self.prog_historico = []
        self.prog_codigo_atual = ""
        self.prog_linguagem = "PYTHON"

        self.vozes = [
            "pt-BR-AntonioNeural",
            "pt-BR-FabioNeural",
            "pt-BR-ThalitaMultilingualNeural",
            "pt-BR-FranciscaNeural",
            "piper:pt_BR-faber-medium",     # voz local offline (precisa do .onnx em vozes/)
        ]

    @property
    def rpm_atual(self):
        return uso_api.rpm()

    @property
    def rpd_atual(self):
        return uso_api.rpd()

    @property
    def tokens_hoje(self):
        return uso_api.tokens()

    @property
    def limite_diario(self):
        return planos.limite_diario()

    @property
    def limite_rpm(self):
        return planos.limite_rpm()

    @property
    def rpd(self):
        return uso_api.rpd()

    @property
    def rpm(self):
        return uso_api.rpm()

    @property
    def tokens(self):
        return uso_api.tokens()

    def mostrar_print(self, png, titulo="", url=""):
        self.topicos_itens = []
        self.topicos_titulo = ""
        self.clima_dados = None
        self.canvas_dados = None
        self.print_png = png
        self.print_titulo = titulo
        self.print_url = (url or "").strip()
        self.print_versao += 1

    def limpar_print(self):
        self.print_png = None
        self.print_titulo = ""
        self.print_url = ""
        self.print_versao += 1
        try:
            import ferramentas
            ferramentas.apagar_print()
        except Exception:
            pass

    def preparar_webcam(self, contagem=1, ativo=True, foto_png=None):
        self.topicos_itens = []
        self.topicos_titulo = ""
        self.clima_dados = None
        self.canvas_dados = None
        self.webcam_ativa = bool(ativo)
        self.webcam_contagem = int(contagem or 0)
        self.webcam_foto_png = foto_png
        self.webcam_aguardando_decisao = False
        self.webcam_versao += 1

    def atualizar_contagem_webcam(self, contagem):
        self.webcam_contagem = int(contagem or 0)
        self.webcam_versao += 1

    def definir_foto_webcam(self, foto_png):
        self.webcam_foto_png = foto_png
        self.webcam_ativa = False
        self.webcam_contagem = 0
        self.webcam_aguardando_decisao = True
        self.webcam_versao += 1
        if foto_png:
            self.mostrar_print(foto_png, "Foto da webcam")

    def exibir_foto_tela_cheia(self, foto_png):
        if foto_png:
            self.webcam_foto_png = foto_png
            self.webcam_ativa = False
            self.webcam_aguardando_decisao = True
            self.webcam_versao += 1
            self.mostrar_print(foto_png, "Foto da webcam")

    def encerrar_webcam(self):
        self.webcam_ativa = False
        self.webcam_contagem = 0
        self.webcam_foto_png = None
        self.webcam_aguardando_decisao = False
        self.webcam_versao += 1

    def iniciar_navegador_ao_vivo(self, status="Abrindo navegador do MAX...", url="https://web.whatsapp.com"):
        self.navegador_ativo = True
        self.navegador_status = (status or "").strip()
        self.navegador_url = (url or "").strip()
        self.navegador_permissao_pendente = ""
        self.navegador_versao += 1

    def alternar_navegador_expandido(self):
        self.navegador_expandido = not self.navegador_expandido
        self.navegador_versao += 1

    def atualizar_navegador_ao_vivo(self, png_bytes=None, status="", url=""):
        self.navegador_ativo = True
        if png_bytes is not None:
            self.navegador_frame_png = png_bytes
        if status:
            self.navegador_status = str(status).strip()
        if url:
            self.navegador_url = str(url).strip()
        self.navegador_versao += 1

    def encerrar_navegador_ao_vivo(self, status=""):
        self.navegador_ativo = False
        self.navegador_expandido = False
        self.navegador_frame_png = None
        self.navegador_permissao_pendente = ""
        if status:
            self.navegador_status = str(status).strip()
        self.navegador_versao += 1

    def mostrar_topicos(self, titulo, itens):
        self.limpar_print()
        self.clima_dados = None
        self.canvas_dados = None
        self.topicos_titulo = (titulo or "Resumo").strip()
        self.topicos_itens = [str(i).strip() for i in (itens or []) if str(i).strip()]
        self.topicos_versao += 1

    def limpar_topicos(self):
        self.topicos_titulo = ""
        self.topicos_itens = []
        self.topicos_versao += 1

    def mostrar_clima(self, dados):
        self.limpar_print()
        self.limpar_topicos()
        self.canvas_dados = None
        self.clima_dados = dados
        self.clima_ja_falou = False
        self.clima_versao += 1

    def limpar_clima(self):
        self.clima_dados = None
        self.clima_ja_falou = False
        self.clima_versao += 1

    def mostrar_canvas(self, dados):
        self.limpar_print()
        self.limpar_topicos()
        self.limpar_clima()
        self.canvas_dados = dados
        self.canvas_versao += 1

    def limpar_canvas(self):
        self.canvas_dados = None
        self.canvas_versao += 1

    def abrir_modal_contato(self, nome_sugerido=""):
        self.contato_nome_sugerido = (nome_sugerido or "").strip()
        self.contato_modal_aberto = True
        self.contato_versao += 1

    def fechar_modal_contato(self):
        self.contato_modal_aberto = False
        self.contato_nome_sugerido = ""
        self.contato_versao += 1

    def iniciar_pomodoro(self, minutos, titulo="Foco / Escola"):
        mins = max(1, int(minutos or 25))
        self.pomodoro_fim = time.time() + mins * 60
        self.pomodoro_titulo = (titulo or "Modo Foco").strip()

    def parar_pomodoro(self):
        self.pomodoro_fim = 0.0
        self.pomodoro_titulo = ""

    def abrir_modal_protocolo(self):
        self.protocolo_modal_aberto = True
        self.protocolo_versao += 1

    def fechar_modal_protocolo(self):
        self.protocolo_modal_aberto = False
        self.protocolo_versao += 1

    def registrar_codigo(self, pedido, resposta, codigo, linguagem="PYTHON"):
        if pedido:
            self.prog_historico.append(("Você", pedido, "", ""))
        if resposta:
            self.prog_historico.append(("MAX", resposta, codigo, linguagem))
        if codigo:
            self.prog_codigo_atual = codigo
            self.prog_linguagem = (linguagem or "PYTHON").upper()