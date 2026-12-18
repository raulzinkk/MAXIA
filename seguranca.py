"""Proteções de rede da versão web (vários usuários no mesmo servidor).

- host_publico / url_publica_segura: impedem que o servidor seja usado para alcançar redes internas
  (localhost, IPs privados, metadados de nuvem).
- instalar_bloqueio_rede: filtro de requisições dentro dos navegadores (Chromium) do servidor.
"""

import ipaddress
import socket
import urllib.parse

HOSTS_BLOQUEADOS = {"localhost", "metadata", "metadata.google.internal"}
SUFIXOS_BLOQUEADOS = (".local", ".internal", ".lan", ".localhost", ".home.arpa")


def _ip_publico(texto):
    try:
        ip = ipaddress.ip_address(texto.split("%")[0])
    except ValueError:
        return None
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return bool(ip.is_global and not ip.is_multicast)


def host_publico(host, resolver=True):
    """True se o nome/IP aponta para a internet pública. Com resolver=True confere o DNS (falha fechada)."""
    host = (host or "").strip().strip("[]").lower().rstrip(".")
    if not host or host in HOSTS_BLOQUEADOS or host.endswith(SUFIXOS_BLOQUEADOS):
        return False
    literal = _ip_publico(host)
    if literal is not None:
        return literal
    if not resolver:
        return True
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    enderecos = {i[4][0] for i in infos}
    return bool(enderecos) and all(_ip_publico(e) for e in enderecos)


def url_publica_segura(url, resolver=True):
    try:
        p = urllib.parse.urlparse(url)
        if p.scheme not in ("http", "https") or not p.hostname:
            return False
        return host_publico(p.hostname, resolver=resolver)
    except Exception:
        return False


def instalar_bloqueio_rede(contexto, navegacao_somente=None, liberar=()):
    """Filtra TODAS as requisições de um contexto do Playwright.

    navegacao_somente: lista de domínios permitidos para a página principal (ex.: whatsapp.com).
    liberar: hosts exatos sempre liberados (uso de testes).
    Observação: com o filtro ligado o Chromium não usa o cache HTTP; o cache do service worker continua.
    """
    permitidos = tuple(h.lower() for h in (navegacao_somente or ()))
    livres = {h.lower() for h in liberar}

    def tratar(rota):
        try:
            req = rota.request
            p = urllib.parse.urlparse(req.url)
            esquema, host = p.scheme, (p.hostname or "").lower()
            if esquema in ("data", "blob", "about"):
                return rota.continue_()
            if esquema not in ("http", "https", "ws", "wss"):
                return rota.abort()
            if host in livres:
                return rota.continue_()
            if not host_publico(host, resolver=False):
                return rota.abort()
            if permitidos:
                principal = False
                try:
                    principal = req.is_navigation_request() and req.frame.parent_frame is None
                except Exception:
                    pass
                if principal and not any(host == d or host.endswith("." + d) for d in permitidos):
                    return rota.abort()
            return rota.continue_()
        except Exception:
            try:
                rota.abort()
            except Exception:
                pass

    contexto.route("**/*", tratar)
