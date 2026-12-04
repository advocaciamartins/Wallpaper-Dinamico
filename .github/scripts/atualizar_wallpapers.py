#!/usr/bin/env python3
"""
Rotacao de wallpapers por pasta de mes.

Estrutura:
  "2026-12 Dezembro/", "2027-01 Janeiro/", ...  -> uma pasta por mes
  arquivadas/                                   -> meses que ja passaram
  wallpapers.txt                                -> lido pelos PCs (gerado aqui)

Regras (rodam a cada envio e todo dia):
1. Garante que existam as pastas do mes atual e dos proximos MESES_A_FRENTE meses
   e remove pastas futuras alem disso que estejam vazias.
2. Imagem solta fora das pastas de mes (ex.: na raiz) vai para a pasta do mes atual.
   Imagem dentro de subpasta de um mes sobe para a pasta do mes.
3. Pasta ativa = mes atual, se tiver imagem. Se estiver vazia, continua o ultimo
   mes que teve imagem (os PCs nunca ficam sem wallpaper).
4. Meses que ja passaram (exceto o ativo) vao para arquivadas/.
5. wallpapers.txt = links raw das imagens da pasta ativa.
   Se nao houver nenhuma imagem, falha e NAO mexe no wallpapers.txt.
"""
import os
import re
import subprocess
import sys
import urllib.parse
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ARQUIVO = "arquivadas"
LISTA = "wallpapers.txt"
EXTENSOES = {".jpg", ".jpeg", ".png", ".bmp"}
FORMATOS_ERRADOS = {".webp", ".heic", ".heif", ".gif", ".tif", ".tiff", ".jfif", ".avif"}
IGNORAR = {ARQUIVO, ".github", ".git"}
MESES = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho",
         "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"]
PADRAO_PASTA = re.compile(r"^(\d{4})-(\d{2})\b")

MESES_A_FRENTE = int(os.environ.get("MESES_A_FRENTE", "1"))
BRANCH = os.environ.get("BRANCH", "main")
REPO = os.environ.get("GITHUB_REPOSITORY", "advocaciamartins/Wallpaper-Dinamico")
BASE_URL = f"https://raw.githubusercontent.com/{REPO}/refs/heads/{BRANCH}/"
HOJE = os.environ.get("HOJE")  # so para teste: "2027-01-01"

resumo = []


def log(msg, nivel=None):
    if nivel:
        print(f"::{nivel}::{msg}")
    else:
        print(msg)
    resumo.append(("AVISO: " if nivel else "") + msg)


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


def nome_pasta(ano, mes):
    return f"{ano:04d}-{mes:02d} {MESES[mes - 1]}"


def chave(pasta):
    m = PADRAO_PASTA.match(pasta.name)
    return (int(m.group(1)), int(m.group(2))) if m else None


def eh_imagem(p):
    return p.is_file() and p.suffix.lower() in EXTENSOES


def destino_livre(pasta, nome):
    p = Path(pasta) / nome
    i = 2
    while p.exists():
        p = Path(pasta) / f"{Path(nome).stem} ({i}){Path(nome).suffix}"
        i += 1
    return p


def mover(origem, pasta):
    Path(pasta).mkdir(parents=True, exist_ok=True)
    dest = destino_livre(pasta, origem.name)
    git("mv", str(origem), str(dest))
    return dest


def criar_pasta_mes(ano, mes):
    pasta = Path(nome_pasta(ano, mes))
    leia = pasta / "README.md"
    if not leia.exists():
        pasta.mkdir(exist_ok=True)
        leia.write_text(
            f"# Wallpapers de {MESES[mes - 1]} {ano}\n\n"
            "Esta pasta é preenchida automaticamente a partir do SharePoint "
            "(RH → Documentos → Rotação de Wallpapers). Não envie imagens por aqui: "
            "o que não estiver no SharePoint é apagado na próxima sincronização.\n",
            encoding="utf-8",
        )
        git("add", str(leia))
    return pasta


def main():
    hoje = datetime.fromisoformat(HOJE) if HOJE else datetime.now(ZoneInfo("America/Sao_Paulo"))
    atual = (hoje.year, hoje.month)

    # 1) Pastas do mes atual e dos proximos meses
    ano, mes = atual
    for _ in range(MESES_A_FRENTE + 1):
        criar_pasta_mes(ano, mes)
        ano, mes = (ano + 1, 1) if mes == 12 else (ano, mes + 1)
    limite = (ano, mes)  # primeiro mes alem do horizonte
    pasta_atual = Path(nome_pasta(*atual))

    # 1b) Pastas futuras alem do horizonte: remove se estiverem vazias (so o README)
    for p in sorted(Path(".").iterdir()):
        if p.is_dir() and chave(p) and chave(p) >= limite:
            if not any(f for f in p.rglob("*") if f.is_file() and f.name != "README.md"):
                git("rm", "-rq", "--ignore-unmatch", str(p))
                if p.exists():
                    for f in sorted(p.rglob("*"), reverse=True):
                        f.unlink() if f.is_file() else f.rmdir()
                    p.rmdir()
                log(f"Pasta futura vazia removida: {p.name}/")

    pastas_mes = sorted((p for p in Path(".").iterdir() if p.is_dir() and chave(p)), key=chave)

    # 2a) Imagens em subpastas de um mes sobem para a pasta do mes
    for pasta in pastas_mes:
        for p in sorted(pasta.rglob("*")):
            if p.parent != pasta and eh_imagem(p):
                dest = mover(p, pasta)
                log(f"Imagem em subpasta movida para {pasta.name}/: {dest.name}")

    # 2b) Imagens soltas -> pasta do mes atual
    for p in sorted(Path(".").rglob("*")):
        if not p.is_file() or p.parts[0] in IGNORAR or chave(Path(p.parts[0])):
            continue
        if p.suffix.lower() in EXTENSOES:
            dest = mover(p, pasta_atual)
            log(f"Imagem enviada fora da pasta do mês; movida para {pasta_atual.name}/: {dest.name}", "warning")

    # Formatos errados em qualquer lugar fora de arquivadas/
    for p in Path(".").rglob("*"):
        if p.is_file() and p.parts[0] not in IGNORAR and p.suffix.lower() in FORMATOS_ERRADOS:
            log(f"Formato não suportado, ignorado: {p} (use JPG ou PNG)", "warning")

    # 3) Pasta ativa
    com_imagem = [p for p in pastas_mes if chave(p) <= atual and any(eh_imagem(f) for f in p.iterdir())]
    if not com_imagem:
        log("Nenhuma pasta de mês (atual ou anterior) tem imagens. O wallpapers.txt NÃO foi alterado.", "error")
        sys.exit(1)
    ativa = com_imagem[-1]
    if ativa != pasta_atual:
        log(f"A pasta {pasta_atual.name}/ ainda está vazia; mantendo {ativa.name}/ na rotação.", "warning")

    # 4) Meses passados (menos o ativo) -> arquivadas/
    for pasta in pastas_mes:
        if chave(pasta) < atual and pasta != ativa:
            dest = Path(ARQUIVO) / pasta.name
            if dest.exists():
                for f in pasta.iterdir():
                    if f.is_file():
                        mover(f, dest)
            else:
                Path(ARQUIVO).mkdir(exist_ok=True)
                git("mv", str(pasta), str(dest))
            log(f"Mês encerrado, arquivado: {pasta.name}/ -> {ARQUIVO}/")

    # 5) wallpapers.txt
    imagens = sorted(f for f in ativa.iterdir() if eh_imagem(f))
    linhas = [BASE_URL + urllib.parse.quote(f.as_posix()) for f in imagens]
    Path(LISTA).write_text("\n".join(linhas) + "\n", encoding="utf-8")
    git("add", LISTA)
    log(f"Em rotação ({ativa.name}, {len(imagens)} imagens): " + ", ".join(f.name for f in imagens))

    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("## Wallpapers\n\n" + "\n".join(f"- {m}" for m in resumo) + "\n")


if __name__ == "__main__":
    main()
