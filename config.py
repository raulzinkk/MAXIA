"""Configurações do MAX salvas em config.json: instrução permanente, permissões, voz
e limites/contadores de uso da API."""

import json
import os
import threading
import time
from collections import deque
from datetime import date
from pathlib import Path

ARQUIVO = Path(__file__).parent / "config.json"
PERMISSOES_PADRAO = {"web": True, "arquivos": True, "apps": True, "whatsapp": True}
LIMITE_DIARIO_PADRAO = 1000     # requisições por dia
LIMITE_RPM_PADRAO = 15          # requisições por minuto


class Config:
    def __init__(self, arquivo=ARQUIVO):
        self.arquivo = Path(arquivo)
        self._lock = threading.Lock()
        self._uso_lock = threading.Lock()
        self.instrucao = ""
        self.permissoes = dict(PERMISSOES_PADRAO)
        self.voz = os.getenv("VOZ_TTS", "pt-BR-AntonioNeural")
        self.limite_diario = LIMITE_DIARIO_PADRAO
        self.limite_rpm = LIMITE_RPM_PADRAO
        self._uso = {"data": str(date.today()), "rpd": 0, "tokens": 0}
        self._marcas = deque()          # instantes das últimas requisições (para o RPM)
        self._carregar()

    @staticmethod
    def _inteiro(valor, padrao):
        try:
            numero = int(valor)
            return numero if numero >= 1 else padrao
        except (TypeError, ValueError):
            return padrao

    def _carregar(self):
        if not self.arquivo.exists():
            return
        try:
            with open(self.arquivo, "r", encoding="utf-8") as f:
                dados = json.load(f)
            self.instrucao = str(dados.get("instrucao", ""))
            for chave, valor in dados.get("permissoes", {}).items():
                if chave in PERMISSOES_PADRAO:
                    self.permissoes[chave] = bool(valor)
            self.voz = dados.get("voz") or self.voz
            self.limite_diario = self._inteiro(dados.get("limite_diario"), LIMITE_DIARIO_PADRAO)
            self.limite_rpm = self._inteiro(dados.get("limite_rpm"), LIMITE_RPM_PADRAO)
            uso = dados.get("uso")
            if isinstance(uso, dict) and uso.get("data") == str(date.today()):
                self._uso = {"data": uso["data"],
                             "rpd": max(0, int(uso.get("rpd", 0))),
                             "tokens": max(0, int(uso.get("tokens", 0)))}
        except (json.JSONDecodeError, OSError, AttributeError, ValueError, TypeError):
            print("[config] config.json ilegível, usando os padrões.")

    def salvar(self):
        with self._lock:
            temporario = self.arquivo.with_suffix(".tmp")
            try:
                with open(temporario, "w", encoding="utf-8") as f:
                    json.dump({"instrucao": self.instrucao,
                               "permissoes": self.permissoes,
                               "voz": self.voz,
                               "limite_diario": self.limite_diario,
                               "limite_rpm": self.limite_rpm,
                               "uso": dict(self._uso)}, f, ensure_ascii=False, indent=2)
                os.replace(temporario, self.arquivo)
            except OSError as erro:
                print(f"[config] não consegui salvar: {erro}")

    # ---------- consumo da API ----------
    def _virar_dia(self):
        hoje = str(date.today())
        if self._uso["data"] != hoje:
            self._uso = {"data": hoje, "rpd": 0, "tokens": 0}

    def registrar_uso(self, tokens=0):
        """Chame depois de cada requisição ao Gemini."""
        with self._uso_lock:
            self._virar_dia()
            self._uso["rpd"] += 1
            self._uso["tokens"] += max(0, int(tokens or 0))
            self._marcas.append(time.time())
        self.salvar()

    def uso_rpm(self):
        agora = time.time()
        with self._uso_lock:
            while self._marcas and agora - self._marcas[0] > 60:
                self._marcas.popleft()
            return len(self._marcas)

    def uso_rpd(self):
        with self._uso_lock:
            self._virar_dia()
            return self._uso["rpd"]

    def uso_tokens(self):
        with self._uso_lock:
            self._virar_dia()
            return self._uso["tokens"]


# instância única usada pelo programa inteiro
config = Config()
