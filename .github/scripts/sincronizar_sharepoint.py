#!/usr/bin/env python3
"""
Sincroniza a pasta do SharePoint com as pastas de mes do repositorio.

O SharePoint e a fonte da verdade: o que esta na pasta do mes la, fica aqui;
o que foi apagado la, sai daqui. Depois disso o atualizar_wallpapers.py
gera o wallpapers.txt normalmente.

No SharePoint (pasta SP_PASTA):
  - cria as pastas do mes atual e dos proximos MESES_A_FRENTE meses e a pasta "Arquivadas";
  - remove (para a lixeira) pastas futuras alem disso que estejam vazias;
  - imagem solta na raiz vai para a pasta do mes atual;
  - meses que ja passaram (exceto o que ainda esta no ar) vao para "Arquivadas";
  - se a pasta do mes no SharePoint estiver vazia e a do repositorio tiver imagens,
    as imagens do repositorio sao copiadas para o SharePoint (evita apagar tudo por engano
    e faz a migracao inicial).

Variaveis de ambiente: SP_TENANT_ID, SP_CLIENT_ID, SP_CLIENT_SECRET (secrets do GitHub),
SP_HOST, SP_SITE, SP_PASTA. Sem os secrets, o script avisa e sai sem erro.
"""
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

EXTENSOES = {".jpg", ".jpeg", ".png", ".bmp"}
MESES = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho",
         "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"]
PADRAO_PASTA = re.compile(r"^(\d{4})-(\d{2})\b")
PASTA_ARQUIVO_SP = "Arquivadas"
NOMES_ANTIGOS_ARQUIVO = ["Arquivo"]
GRAPH = "https://graph.microsoft.com/v1.0"
LIMITE_UPLOAD_SIMPLES = 4 * 1024 * 1024


def log(msg, nivel=None):
    print(f"::{nivel}::{msg}" if nivel else msg)


def nome_pasta(ano, mes):
    return f"{ano:04d}-{mes:02d} {MESES[mes - 1]}"


def chave(nome):
    m = PADRAO_PASTA.match(nome)
    return (int(m.group(1)), int(m.group(2))) if m else None


def eh_imagem_nome(nome):
    return Path(nome).suffix.lower() in EXTENSOES


class Graph:
    """Cliente minimo do Microsoft Graph (client credentials)."""

    def __init__(self, tenant, client_id, secret):
        dados = urllib.parse.urlencode({
            "client_id": client_id, "client_secret": secret,
            "scope": "https://graph.microsoft.com/.default", "grant_type": "client_credentials",
        }).encode()
        url = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
        with urllib.request.urlopen(urllib.request.Request(url, data=dados)) as r:
            self.token = json.load(r)["access_token"]

    def _req(self, metodo, url, corpo=None, tipo="application/json", auth=True):
        if not url.startswith("http"):
            url = GRAPH + url
        headers = {"Content-Type": tipo}
        if auth:
            headers["Authorization"] = f"Bearer {self.token}"
        if corpo is not None and tipo == "application/json":
            corpo = json.dumps(corpo).encode()
        req = urllib.request.Request(url, data=corpo, method=metodo, headers=headers)
        try:
            with urllib.request.urlopen(req) as r:
                txt = r.read()
                return json.loads(txt) if txt and r.headers.get_content_type() == "application/json" else txt
        except urllib.error.HTTPError as e:
            e.corpo = e.read().decode(errors="replace")
            raise

    # --- operacoes usadas pelo sincronizador ---
    def resolver_drive(self, host, site):
        s = self._req("GET", f"/sites/{host}:/{site.strip('/')}")
        d = self._req("GET", f"/sites/{s['id']}/drive")
        return d["id"]

    def item_por_caminho(self, drive, caminho):
        try:
            return self._req("GET", f"/drives/{drive}/root:/{urllib.parse.quote(caminho)}")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise

    def filhos(self, drive, item_id):
        url = f"/drives/{drive}/items/{item_id}/children?$top=200"
        itens = []
        while url:
            r = self._req("GET", url)
            itens += r.get("value", [])
            url = r.get("@odata.nextLink")
        return itens

    def criar_pasta(self, drive, pai_id, nome):
        try:
            return self._req("POST", f"/drives/{drive}/items/{pai_id}/children",
                             {"name": nome, "folder": {}, "@microsoft.graph.conflictBehavior": "fail"})
        except urllib.error.HTTPError as e:
            if e.code == 409:
                return None
            raise

    def mover(self, drive, item_id, destino_id):
        return self._req("PATCH", f"/drives/{drive}/items/{item_id}?@microsoft.graph.conflictBehavior=rename",
                         {"parentReference": {"id": destino_id}})

    def renomear(self, drive, item_id, nome):
        return self._req("PATCH", f"/drives/{drive}/items/{item_id}", {"name": nome})

    def excluir(self, drive, item_id):
        """Vai para a lixeira do site (recuperavel)."""
        return self._req("DELETE", f"/drives/{drive}/items/{item_id}")

    def baixar(self, item):
        url = item.get("@microsoft.graph.downloadUrl")
        with urllib.request.urlopen(url) as r:
            return r.read()

    def enviar(self, drive, pai_id, nome, dados):
        alvo = f"/drives/{drive}/items/{pai_id}:/{urllib.parse.quote(nome)}:"
        if len(dados) <= LIMITE_UPLOAD_SIMPLES:
            return self._req("PUT", alvo + "/content", dados, tipo="application/octet-stream")
        sessao = self._req("POST", alvo + "/createUploadSession",
                           {"item": {"@microsoft.graph.conflictBehavior": "replace"}})
        url, pos, bloco = sessao["uploadUrl"], 0, 5 * 1024 * 1024
        while pos < len(dados):
            fim = min(pos + bloco, len(dados))
            req = urllib.request.Request(url, data=dados[pos:fim], method="PUT", headers={
                "Content-Length": str(fim - pos), "Content-Range": f"bytes {pos}-{fim - 1}/{len(dados)}"})
            urllib.request.urlopen(req).read()
            pos = fim


def arquivos_recursivos(g, drive, pasta_id, prefixo=""):
    """Imagens dentro da pasta, inclusive subpastas (a pessoa pode arrastar uma pasta)."""
    saida = []
    for it in g.filhos(drive, pasta_id):
        if "folder" in it:
            saida += arquivos_recursivos(g, drive, it["id"], prefixo + it["name"] + "/")
        elif eh_imagem_nome(it["name"]):
            saida.append(it)
        else:
            log(f"SharePoint: arquivo ignorado (use JPG ou PNG): {prefixo}{it['name']}", "warning")
    return saida


def sincronizar(g, drive, pasta_sp, hoje, meses_a_frente=1, raiz_repo=Path(".")):
    atual = (hoje.year, hoje.month)

    raiz = g.item_por_caminho(drive, pasta_sp)
    if raiz is None:
        log(f"Pasta '{pasta_sp}' não encontrada no SharePoint.", "error")
        sys.exit(1)

    # 1) Pastas de mes e Arquivo no SharePoint
    ano, mes = atual
    for _ in range(meses_a_frente + 1):
        if g.criar_pasta(drive, raiz["id"], nome_pasta(ano, mes)):
            log(f"SharePoint: pasta criada {nome_pasta(ano, mes)}")
        ano, mes = (ano + 1, 1) if mes == 12 else (ano, mes + 1)
    limite = (ano, mes)  # primeiro mes alem do horizonte

    filhos = g.filhos(drive, raiz["id"])
    nomes = {it["name"]: it for it in filhos if "folder" in it}
    if PASTA_ARQUIVO_SP not in nomes:
        antigo = next((nomes[n] for n in NOMES_ANTIGOS_ARQUIVO if n in nomes), None)
        if antigo:
            g.renomear(drive, antigo["id"], PASTA_ARQUIVO_SP)
            log(f"SharePoint: pasta '{antigo['name']}' renomeada para '{PASTA_ARQUIVO_SP}'")
        else:
            g.criar_pasta(drive, raiz["id"], PASTA_ARQUIVO_SP)

    # Pastas futuras alem do horizonte: vazias vao para a lixeira
    for it in filhos:
        if "folder" in it and chave(it["name"]) and chave(it["name"]) >= limite:
            if not g.filhos(drive, it["id"]):
                g.excluir(drive, it["id"])
                log(f"SharePoint: pasta futura vazia removida: {it['name']}")

    filhos = g.filhos(drive, raiz["id"])
    pastas = {it["name"]: it for it in filhos if "folder" in it}
    arquivo_sp = pastas[PASTA_ARQUIVO_SP]
    pasta_atual_sp = pastas[nome_pasta(*atual)]

    # 2) Imagens soltas na raiz do SharePoint -> pasta do mes atual
    for it in filhos:
        if "file" in it and eh_imagem_nome(it["name"]):
            g.mover(drive, it["id"], pasta_atual_sp["id"])
            log(f"SharePoint: imagem solta movida para {pasta_atual_sp['name']}: {it['name']}", "warning")

    pastas_mes = sorted((n for n in pastas if chave(n)), key=chave)

    # 3) Descobre o que tem em cada pasta e qual mes esta no ar
    remotos_por_pasta, locais_por_pasta = {}, {}
    for nome in pastas_mes:
        local = raiz_repo / nome
        remotos_por_pasta[nome] = arquivos_recursivos(g, drive, pastas[nome]["id"])
        locais_por_pasta[nome] = sorted(p for p in local.iterdir() if p.is_file() and eh_imagem_nome(p.name)) \
            if local.is_dir() else []
    com_imagem = [n for n in pastas_mes
                  if chave(n) <= atual and (remotos_por_pasta[n] or locais_por_pasta[n])]
    ativa = com_imagem[-1] if com_imagem else None

    # 4) Espelha (SharePoint -> repositorio) o mes no ar e os futuros
    for nome in pastas_mes:
        if chave(nome) < atual and nome != ativa:
            continue
        local = raiz_repo / nome
        local.mkdir(exist_ok=True)
        remotos, locais = remotos_por_pasta[nome], locais_por_pasta[nome]

        if not remotos and locais:
            # SharePoint vazio, repositorio com imagens: copia para o SharePoint em vez de apagar
            for p in locais:
                g.enviar(drive, pastas[nome]["id"], p.name, p.read_bytes())
                log(f"SharePoint: copiada do repositório para {nome}: {p.name}")
            continue

        nomes_remotos = set()
        for it in remotos:
            nm = it["name"]
            if nm in nomes_remotos:
                nm = f"{Path(nm).stem} ({len(nomes_remotos)}){Path(nm).suffix}"
            nomes_remotos.add(nm)
            destino = local / nm
            dados = g.baixar(it)
            if not destino.exists() or destino.read_bytes() != dados:
                destino.write_bytes(dados)
                log(f"Baixada do SharePoint: {nome}/{nm}")
        for p in locais:
            if p.name not in nomes_remotos:
                p.unlink()
                log(f"Removida (apagada no SharePoint): {nome}/{p.name}")

    # 5) Meses passados no SharePoint -> Arquivo (menos o que ainda esta no ar)
    for nome in pastas_mes:
        if chave(nome) < atual and nome != ativa:
            g.mover(drive, pastas[nome]["id"], arquivo_sp["id"])
            log(f"SharePoint: mês encerrado movido para {PASTA_ARQUIVO_SP}: {nome}")

    log(f"Sincronização concluída. No ar: {ativa or 'nenhuma pasta com imagens'}")


def main():
    tenant, cid, secret = (os.environ.get(k, "").strip() for k in ("SP_TENANT_ID", "SP_CLIENT_ID", "SP_CLIENT_SECRET"))
    if not (tenant and cid and secret):
        log("Secrets do SharePoint não configurados; sincronização pulada.", "warning")
        return
    hoje_env = os.environ.get("HOJE")
    hoje = datetime.fromisoformat(hoje_env) if hoje_env else datetime.now(ZoneInfo("America/Sao_Paulo"))
    try:
        g = Graph(tenant, cid, secret)
        drive = g.resolver_drive(os.environ["SP_HOST"], os.environ["SP_SITE"])
        sincronizar(g, drive, os.environ["SP_PASTA"], hoje, int(os.environ.get("MESES_A_FRENTE", "1")))
    except urllib.error.HTTPError as e:
        log(f"Erro do Microsoft Graph {e.code} em {e.url}: {getattr(e, 'corpo', '')[:500]}", "error")
        sys.exit(1)


if __name__ == "__main__":
    main()
