"""MAX Web: servidor FastAPI.

Rodar:  uvicorn servidor:app --host 0.0.0.0 --port 8000
Acesso restrito: só entram e-mails de EMAILS_PERMITIDOS que tenham conta criada por você no Supabase.
"""

import asyncio
import io
import json
import os
import re
import time
import urllib.parse
import uuid
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

import edge_tts
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import contexto
import cotas
import web_auth
import whatsapp_web
from nuvem import agora_iso

PASTA_STATIC = Path(__file__).parent / "static"
LIMITE_UPLOAD = 15 * 1024 * 1024
MAX_TEXTO = 1000
SEM_PEDIDOS = None                      # criado no startup (precisa do loop de eventos)
EXT_BLOQUEADAS = {".exe", ".bat", ".cmd", ".com", ".scr", ".msi", ".ps1", ".vbs", ".dll", ".jar", ".hta", ".reg"}

# voz: (voz edge-tts, ajuste de velocidade %, ajuste de tom Hz)
PERFIS_VOZ = {
    "jarvis": ("pt-BR-FabioNeural", 6, -6),
    "antonio": ("pt-BR-AntonioNeural", 4, -2),
    "thalita": ("pt-BR-ThalitaMultilingualNeural", 3, 0),
    "francisca": ("pt-BR-FranciscaNeural", 3, 1),
}
# o humor mexe na velocidade e no tom da voz
PROSODIA_HUMOR = {"alegria": (8, 4), "raiva": (6, -4), "tristeza": (-12, -6), "medo": (10, 6), "surpresa": (5, 8)}


def _avisos_de_configuracao():
    if not web_auth.emails_permitidos():
        print("[ATENÇÃO] EMAILS_PERMITIDOS está vazio: ninguém consegue entrar. Defina no .env.")
    if not (os.getenv("SUPABASE_URL") and os.getenv("SUPABASE_ANON_KEY")):
        print("[ATENÇÃO] Falta SUPABASE_URL / SUPABASE_ANON_KEY: o login não vai funcionar.")
    if not (os.getenv("GEMINI_API_KEY") or os.getenv("GEMINI_KEYS") or os.getenv("GROQ_API_KEY")
            or os.getenv("HF_TOKEN")):
        print("[ATENÇÃO] Nenhuma chave de IA configurada (GEMINI_KEYS, GROQ_API_KEY ou HF_TOKEN).")
    print(f"[MAX Web] limite mensal padrão: {cotas.limite_de('x@x')} requisições por usuário.")


@asynccontextmanager
async def lifespan(app):
    global SEM_PEDIDOS
    SEM_PEDIDOS = asyncio.Semaphore(int(os.getenv("MAX_PEDIDOS_SIMULTANEOS", "6")))
    _avisos_de_configuracao()

    async def faxina():
        while True:
            await asyncio.sleep(60)
            try:
                await asyncio.to_thread(whatsapp_web.fechar_ociosos)
                await asyncio.to_thread(contexto.limpar_ociosos)
            except Exception as erro:
                print(f"[faxina] {erro}")

    tarefa = asyncio.create_task(faxina())
    yield
    tarefa.cancel()
    for u in contexto.todos():
        u.fechar()


app = FastAPI(title="MAX Web", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def cabecalhos_seguranca(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault("Permissions-Policy", "microphone=(self), camera=(self), display-capture=(self)")
    if request.url.path.startswith("/api/"):
        resp.headers.setdefault("Cache-Control", "no-store")
    return resp


# ======================================================================
# Autenticação
# ======================================================================
def _ip(request: Request):
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        return xff.split(",")[-1].strip()
    return request.client.host if request.client else "?"


def _usuario(request: Request):
    info = web_auth.validar_token(web_auth.token_do_cabecalho(request.headers.get("authorization")))
    if not info:
        raise HTTPException(401, "Sessão inválida ou expirada. Entre de novo.")
    return contexto.obter(info["uid"], info["email"], info["nome"])


class Login(BaseModel):
    email: str
    senha: str


@app.post("/api/auth/entrar")
async def api_entrar(req: Login, request: Request):
    try:
        token, info = await asyncio.to_thread(web_auth.entrar, req.email, req.senha, _ip(request))
    except web_auth.ErroLogin as erro:
        raise HTTPException(erro.codigo, erro.mensagem)
    return {"token": token, "email": info["email"], "nome": info["nome"],
            "cota": cotas.consultar(info["uid"], info["email"])}


@app.get("/api/eu")
async def api_eu(request: Request):
    u = _usuario(request)
    return {"email": u.email, "nome": u.nome, "cota": cotas.consultar(u.uid, u.email)}


# ======================================================================
# Voz do MAX (edge-tts no servidor)
# ======================================================================
_tts_uso = {}


class PedidoTTS(BaseModel):
    texto: str
    voz: str = "jarvis"
    humor: str = ""


def _limpar_para_fala(texto):
    texto = re.sub(r"https?://\S+", "link", texto)
    texto = re.sub(r"[*_`#>~|\[\]]", "", texto)
    return re.sub(r"\s+", " ", texto).strip()


async def _sintetizar(texto, voz, humor):
    nome, taxa, tom = PERFIS_VOZ.get(voz, PERFIS_VOZ["jarvis"])
    dt, dp = PROSODIA_HUMOR.get(humor, (0, 0))
    ultimo = None
    for _ in range(2):
        try:
            com = edge_tts.Communicate(texto, nome, rate=f"{taxa + dt:+d}%", pitch=f"{tom + dp:+d}Hz")
            buf = io.BytesIO()

            async def ler():
                async for pedaco in com.stream():
                    if pedaco["type"] == "audio":
                        buf.write(pedaco["data"])

            await asyncio.wait_for(ler(), timeout=15)
            if buf.tell() > 0:
                return buf.getvalue()
        except Exception as erro:
            ultimo = erro
    raise RuntimeError(str(ultimo or "áudio vazio"))


@app.post("/api/tts")
async def api_tts(req: PedidoTTS, request: Request):
    u = _usuario(request)
    uso = _tts_uso.setdefault(u.uid, deque(maxlen=80))
    agora = time.time()
    while uso and agora - uso[0] > 60:
        uso.popleft()
    if len(uso) >= 60:
        raise HTTPException(429, "Muitos áudios em pouco tempo.")
    uso.append(agora)
    texto = _limpar_para_fala(req.texto)[:700]
    if not texto:
        raise HTTPException(400, "Sem texto.")
    try:
        audio = await _sintetizar(texto, req.voz, req.humor)
    except Exception as erro:
        print(f"[tts] falhou: {erro}")
        raise HTTPException(503, "Não consegui gerar a voz agora.")
    return Response(content=audio, media_type="audio/mpeg")


# ======================================================================
# Anexos (arquivo, foto da câmera, captura de tela)
# ======================================================================
def _guardar_upload(u, nome, dados):
    seguro = re.sub(r"[^\w.\- ]", "_", Path(nome).name)[:80].strip() or "arquivo"
    if Path(seguro).suffix.lower() in EXT_BLOQUEADAS:
        raise ValueError("Esse tipo de arquivo não é permitido.")
    pasta = u.pasta / "uploads"
    pasta.mkdir(parents=True, exist_ok=True)
    antigos = sorted(pasta.iterdir(), key=lambda p: p.stat().st_mtime)
    for velho in antigos[:-9]:
        try:
            velho.unlink()
        except OSError:
            pass
    destino = pasta / f"{int(time.time())}_{seguro}"
    destino.write_bytes(dados)
    u.ultimo_upload = destino
    tipo = "arquivo"
    try:
        from PIL import Image, ImageOps
        Image.MAX_IMAGE_PIXELS = 40_000_000
        img = Image.open(io.BytesIO(dados))
        img.load()
        img = ImageOps.exif_transpose(img).convert("RGB")
        img.thumbnail((1600, 1600))
        saida = io.BytesIO()
        img.save(saida, "PNG")
        u.imagem_pendente = saida.getvalue()
        tipo = "imagem"
    except Exception:
        u.imagem_pendente = None
    nome_nota = re.sub(r"[^\w.\- ]", "", seguro)[:60]
    u.nota_anexo = (f"\n[O usuário anexou a imagem '{nome_nota}': ela está visível para você.]" if tipo == "imagem"
                    else f"\n[O usuário anexou o arquivo '{nome_nota}'. Para mandá-lo a alguém pelo WhatsApp use "
                         "whatsapp_enviar_arquivo.]")
    return seguro, tipo


@app.post("/api/upload")
async def api_upload(request: Request):
    u = _usuario(request)
    nome = urllib.parse.unquote(request.headers.get("x-nome", "arquivo"))
    corpo = bytearray()
    async for pedaco in request.stream():
        corpo += pedaco
        if len(corpo) > LIMITE_UPLOAD:
            raise HTTPException(413, "Arquivo grande demais (máximo 15 MB).")
    if not corpo:
        raise HTTPException(400, "Arquivo vazio.")
    try:
        seguro, tipo = await asyncio.to_thread(_guardar_upload, u, nome, bytes(corpo))
    except ValueError as erro:
        raise HTTPException(400, str(erro))
    return {"ok": True, "nome": seguro, "tipo": tipo}


@app.post("/api/upload/limpar")
async def api_upload_limpar(request: Request):
    u = _usuario(request)
    u.ultimo_upload, u.imagem_pendente, u.nota_anexo = None, None, ""
    return {"ok": True}


# ======================================================================
# Conectores e tarefas (telas do site)
# ======================================================================
class ValorConector(BaseModel):
    valor: str = ""


@app.get("/api/conectores")
async def api_conectores(request: Request):
    return _usuario(request).conectores.publico()


@app.post("/api/conectores/{app_nome}")
async def api_conectar(app_nome: str, req: ValorConector, request: Request):
    u = _usuario(request)
    ok, msg = await asyncio.to_thread(u.conectores.conectar, app_nome, req.valor)
    if not ok:
        raise HTTPException(400, msg)
    return {"ok": True, "mensagem": msg, "conectores": u.conectores.publico()}


@app.delete("/api/conectores/{app_nome}")
async def api_desconectar(app_nome: str, request: Request):
    u = _usuario(request)
    return {"ok": True, "mensagem": u.conectores.desconectar(app_nome), "conectores": u.conectores.publico()}


@app.post("/api/conectores/{app_nome}/testar")
async def api_testar(app_nome: str, request: Request):
    u = _usuario(request)
    return {"mensagem": await asyncio.to_thread(u.conectores.testar, app_nome)}


def _tarefas_publicas(u):
    itens = [i for i in u.tarefas.exportar() if not i["removido"]]
    itens.sort(key=lambda i: (i["status"] == "concluido", i["lembrar_em"] is None, i["lembrar_em"] or "", i["criado_em"]))
    return [{"id": i["id"], "titulo": i["titulo"], "status": i["status"], "lembrar_em": i["lembrar_em"]}
            for i in itens]


def _alterar_tarefa(u, tid, acao):
    t = u.tarefas
    with t._lock:
        for i in t.itens:
            if i["id"] == tid and not i["removido"]:
                if acao == "concluir":
                    i["status"], i["concluido_em"] = "concluido", agora_iso()
                else:
                    i["removido"] = True
                i["atualizado_em"] = agora_iso()
                t._salvar()
                return True
    return False


class NovaTarefa(BaseModel):
    titulo: str
    quando: str = ""


@app.get("/api/tarefas")
async def api_tarefas(request: Request):
    return _tarefas_publicas(_usuario(request))


@app.post("/api/tarefas")
async def api_tarefa_nova(req: NovaTarefa, request: Request):
    u = _usuario(request)
    msg = u.tarefas.adicionar(req.titulo[:200], req.quando[:25])
    return {"mensagem": msg, "tarefas": _tarefas_publicas(u)}


@app.post("/api/tarefas/{tid}/concluir")
async def api_tarefa_concluir(tid: str, request: Request):
    u = _usuario(request)
    _alterar_tarefa(u, tid, "concluir")
    return _tarefas_publicas(u)


@app.delete("/api/tarefas/{tid}")
async def api_tarefa_remover(tid: str, request: Request):
    u = _usuario(request)
    _alterar_tarefa(u, tid, "remover")
    return _tarefas_publicas(u)


# ======================================================================
# WebSocket principal
# ======================================================================
def _rodar_cerebro(u, texto, tom, modo_codigo, imagem):
    """Roda na thread de trabalho: o usuário é definido aqui para que as ferramentas enxerguem os dados dele."""
    marca = contexto.definir(u)
    try:
        cb = u.cerebro()
        u.estado.humor_max = ""
        resposta = cb.responder(texto, tom=tom, modo_codigo=modo_codigo, imagem_png=imagem)
        u.estado.humor_max = cb.humor
        return resposta, cb.humor, cb.falhou
    finally:
        contexto.resetar(marca)


async def _pedido(u, texto, modo_codigo):
    if not u.trava.acquire(blocking=False):
        u.emitir({"tipo": "erro", "texto": "Ainda estou respondendo ao pedido anterior. Já volto a você."})
        return
    try:
        texto = (texto or "").strip()[:MAX_TEXTO]
        if len(re.sub(r"[\W_]+", "", texto)) < 2:
            u.emitir({"tipo": "resposta_vazia"})
            return
        ok, cota, mes = cotas.reservar(u.uid, u.email)
        if not ok:
            u.emitir({"tipo": "resposta", "humor": "tristeza", "cota": cota, "sem_cota": True,
                      "texto": f"Você já usou as {cota['limite']} requisições deste mês. "
                               f"Elas voltam em {cota['renova']}."})
            return
        imagem, nota = u.imagem_pendente, u.nota_anexo
        u.imagem_pendente, u.nota_anexo = None, ""
        tom = "pergunta" if texto.rstrip().endswith("?") else None
        u.emitir({"tipo": "cota", "cota": cota})
        try:
            async with SEM_PEDIDOS:
                resposta, humor, falhou = await asyncio.to_thread(_rodar_cerebro, u, texto + nota, tom,
                                                                  modo_codigo, imagem)
        except Exception as erro:
            print(f"[pedido] erro: {type(erro).__name__}: {erro}")
            cota = cotas.devolver(u.uid, u.email, mes)
            u.emitir({"tipo": "erro", "texto": "Tive um problema para responder agora. Não gastei sua requisição.",
                      "cota": cota})
            return
        if falhou:
            cota = cotas.devolver(u.uid, u.email, mes)
        u.emitir({"tipo": "resposta", "texto": resposta, "humor": humor, "cota": cota, "falhou": bool(falhou)})
    finally:
        u.trava.release()


async def _bomba(ws, u, meu_id):
    """Única tarefa que ESCREVE no WebSocket: eventos do usuário, quadros do navegador e lembretes."""
    enviado = -1
    ultimo_lembrete = time.time()
    while True:
        if u.conexao_id != meu_id:
            await ws.send_text(json.dumps({"tipo": "sessao_substituida"}))
            await ws.close(code=4409)
            return
        enviou = False
        for _ in range(60):
            try:
                ev = u.eventos.get_nowait()
            except Exception:
                break
            await ws.send_text(json.dumps(ev, ensure_ascii=False, default=str))
            enviou = True
        st = u.estado
        if st.navegador_ativo and st.navegador_frame and st.navegador_versao != enviado:
            enviado = st.navegador_versao
            await ws.send_bytes(b"\x01" + st.navegador_frame)
            enviou = True
        if time.time() - ultimo_lembrete > 20:
            ultimo_lembrete = time.time()
            for frase in u.tarefas.lembretes_vencidos():
                await ws.send_text(json.dumps({"tipo": "lembrete", "texto": frase}, ensure_ascii=False))
            u.ultimo_acesso = time.time()
        await asyncio.sleep(0.03 if enviou else 0.08)


async def _tratar_nav(u, msg):
    acao = msg.get("acao")
    if acao == "abrir":
        res = await asyncio.to_thread(u.whatsapp().mostrar_navegador)
        if res.startswith("Não consegui"):
            u.emitir({"tipo": "erro", "texto": res})
    elif acao == "fechar":
        if u._wa is not None:
            u._wa.esconder_card()
        else:
            u.estado.navegador_ativo = False
    elif acao == "desconectar":
        res = await asyncio.to_thread(u.whatsapp().desconectar)
        u.emitir({"tipo": "aviso", "texto": res})
    elif acao in ("clique", "roda", "texto", "colar", "tecla"):
        if u._wa is not None:
            u._wa.entrada(acao, msg)


@app.websocket("/ws")
async def ws_principal(ws: WebSocket):
    await ws.accept()
    try:
        primeira = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=10))
    except Exception:
        await ws.close(code=4400)
        return
    info = web_auth.validar_token(primeira.get("token")) if primeira.get("tipo") == "auth" else None
    if not info:
        await ws.close(code=4401)
        return
    u = contexto.obter(info["uid"], info["email"], info["nome"])
    meu_id = uuid.uuid4().hex
    u.conexao_id = meu_id
    u.conexoes += 1
    while not u.eventos.empty():
        try:
            u.eventos.get_nowait()
        except Exception:
            break
    bomba = None
    try:
        saudacao = await asyncio.to_thread(u.tarefas.resumo_abertura)
        wa_conectado = u._wa.esta_conectado() if u._wa else (
            (u.pasta / "whatsapp_sessao.json").exists() and (u.pasta / "whatsapp").exists())
        await ws.send_text(json.dumps({
            "tipo": "pronto", "email": u.email, "nome": u.nome, "saudacao": saudacao or "",
            "cota": cotas.consultar(u.uid, u.email), "wa_conectado": bool(wa_conectado),
            "pomodoro": {"fim": u.estado.pomodoro_fim, "titulo": u.estado.pomodoro_titulo},
        }, ensure_ascii=False))
        bomba = asyncio.create_task(_bomba(ws, u, meu_id))
        while True:
            texto = await ws.receive_text()
            if len(texto) > 20000:
                continue
            try:
                msg = json.loads(texto)
            except ValueError:
                continue
            if not web_auth.email_permitido(u.email):
                await ws.close(code=4401)
                return
            u.ultimo_acesso = time.time()
            tipo = msg.get("tipo")
            if tipo == "mensagem":
                asyncio.create_task(_pedido(u, str(msg.get("texto", "")), bool(msg.get("modo_codigo"))))
            elif tipo == "confirmacao":
                u.responder_confirmacao(str(msg.get("id", "")), bool(msg.get("ok")))
            elif tipo == "nav":
                asyncio.create_task(_tratar_nav(u, msg))
    except (WebSocketDisconnect, RuntimeError):
        pass
    except Exception as erro:
        print(f"[ws] {type(erro).__name__}: {erro}")
    finally:
        u.conexoes = max(0, u.conexoes - 1)
        if bomba is not None:
            bomba.cancel()
        if u.conexoes == 0:
            u.estado.navegador_ativo = False


# ======================================================================
# Páginas
# ======================================================================
@app.get("/saude")
async def saude():
    return {"ok": True}


PASTA_STATIC.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=str(PASTA_STATIC)), name="static")


@app.get("/")
async def pagina_inicial():
    index = PASTA_STATIC / "index.html"
    if not index.exists():
        return JSONResponse({"status": "Servidor MAX Web online (falta static/index.html)."})
    return FileResponse(index, headers={"Cache-Control": "no-cache"})
