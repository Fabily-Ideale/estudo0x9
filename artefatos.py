from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from iterar import MARCADOR, ErroUso

CONSOLIDADO = "todas_as_respostas.txt"


@dataclass(frozen=True)
class Artefato:
    linha: str
    origem: Path
    nome: str


@dataclass(frozen=True)
class Coleta:
    artefatos: list[Artefato]
    sem_conteudo: list[str]
    nao_concluidas: list[str]


def listar_execucoes(saida: Path) -> list[Path]:
    if not saida.is_dir():
        raise ErroUso(f"Pasta de saída não encontrada: {saida}")
    execucoes = sorted(pasta for pasta in saida.iterdir() if (pasta / "linhas").is_dir())
    if not execucoes:
        raise ErroUso(f"Nenhum resultado encontrado em: {saida}")
    return execucoes


def localizar_arquivos(pasta_linha: Path) -> list[Artefato]:
    raiz = pasta_linha / "arquivos"
    return [
        Artefato(pasta_linha.name, caminho, "_".join(caminho.relative_to(raiz).parts))
        for caminho in sorted(raiz.rglob("*"))
        if caminho.is_file()
    ]


def localizar_texto(pasta_linha: Path) -> list[Artefato]:
    resposta = pasta_linha / "resposta.txt"
    if not resposta.is_file() or not resposta.read_text(encoding="utf-8").strip():
        return []
    return [Artefato(pasta_linha.name, resposta, f"{pasta_linha.name}.txt")]


def coletar(execucao: Path, localizar: Callable[[Path], list[Artefato]]) -> Coleta:
    coleta = Coleta([], [], [])
    for pasta_linha in sorted(pasta for pasta in (execucao / "linhas").iterdir() if pasta.is_dir()):
        if not (pasta_linha / MARCADOR).is_file():
            coleta.nao_concluidas.append(pasta_linha.name)
            continue
        encontrados = localizar(pasta_linha)
        coleta.artefatos.extend(encontrados)
        if not encontrados:
            coleta.sem_conteudo.append(pasta_linha.name)
    return coleta


def resolver_nomes(artefatos: list[Artefato]) -> list[tuple[Artefato, str]]:
    repeticoes = Counter(artefato.nome.casefold() for artefato in artefatos)
    usados = {nome for nome, quantidade in repeticoes.items() if quantidade == 1}
    resolvidos = []
    for artefato in artefatos:
        nome = artefato.nome
        if repeticoes[nome.casefold()] > 1:
            base = Path(f"{artefato.linha}_{nome}")
            nome, contador = base.name, 2
            while nome.casefold() in usados:
                nome = f"{base.stem}_{contador}{base.suffix}"
                contador += 1
            usados.add(nome.casefold())
        resolvidos.append((artefato, nome))
    return resolvidos


def substituir_pasta(destino: Path, preencher: Callable[[Path], None]) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".montagem_", dir=destino.parent) as temporaria:
        nova, antiga = Path(temporaria) / "nova", Path(temporaria) / "antiga"
        nova.mkdir()
        preencher(nova)
        if destino.exists():
            destino.rename(antiga)
        try:
            nova.rename(destino)
        except OSError:
            if antiga.exists():
                antiga.rename(destino)
            raise


def juntar_arquivos(coleta: Coleta, destino: Path) -> None:
    def preencher(pasta: Path) -> None:
        for artefato, nome in resolver_nomes(coleta.artefatos):
            shutil.copy2(artefato.origem, pasta / nome)

    substituir_pasta(destino, preencher)


def juntar_textos(coleta: Coleta, destino: Path) -> None:
    def preencher(pasta: Path) -> None:
        individuais = pasta / "por_linha"
        individuais.mkdir()
        with (pasta / CONSOLIDADO).open("w", encoding="utf-8") as consolidado:
            for artefato in coleta.artefatos:
                shutil.copy2(artefato.origem, individuais / artefato.nome)
                texto = artefato.origem.read_text(encoding="utf-8").strip()
                consolidado.write(f"===== {artefato.linha} =====\n{texto}\n\n")

    substituir_pasta(destino, preencher)


def confirmar(pergunta: str) -> bool:
    return input(f"{pergunta} [s/N]: ").strip().casefold() in {"s", "sim"}


def escolher(titulo: str, opcoes: list[str], saida: str) -> int:
    print(f"\n{titulo}")
    for posicao, opcao in enumerate(opcoes, 1):
        print(f"  {posicao}. {opcao}")
    print(f"  0. {saida}")
    while True:
        resposta = input("Opção: ").strip()
        if resposta.isdecimal() and int(resposta) <= len(opcoes):
            return int(resposta)
        print(f"Digite um número de 0 a {len(opcoes)}.")


def executar_acao(
    coleta: Coleta, destino: Path, juntar: Callable[[Coleta, Path], None], tipo: str
) -> None:
    if coleta.nao_concluidas:
        print(f"Linhas não concluídas, ignoradas: {', '.join(coleta.nao_concluidas)}")
    if coleta.sem_conteudo:
        print(f"Linhas concluídas sem {tipo}: {', '.join(coleta.sem_conteudo)}")
    if not coleta.artefatos:
        print(f"Nada para juntar: nenhuma linha concluída tem {tipo}.")
        return
    if destino.exists() and not confirmar(f"{destino} já existe e será refeita do zero. Substituir?"):
        print("Nada foi alterado.")
        return
    juntar(coleta, destino)
    print(f"Itens reunidos: {len(coleta.artefatos)}\nPasta: {destino}")


def menu(saida: Path, destino: Path) -> None:
    execucoes = listar_execucoes(saida)
    execucao = execucoes[0]
    if len(execucoes) > 1:
        escolha = escolher("Qual resultado deseja usar?", [pasta.name for pasta in execucoes], "Sair")
        if not escolha:
            return
        execucao = execucoes[escolha - 1]

    acoes = (
        ("Juntar todos os arquivos gerados em uma pasta", localizar_arquivos, juntar_arquivos, "arquivos"),
        ("Juntar todas as respostas de texto", localizar_texto, juntar_textos, "textos"),
    )
    while escolha := escolher(f"Artefatos de: {execucao.name}", [acao[0] for acao in acoes], "Sair"):
        _, localizar, juntar, tipo = acoes[escolha - 1]
        try:
            executar_acao(coletar(execucao, localizar), destino / execucao.name / tipo, juntar, tipo)
        except (OSError, UnicodeDecodeError) as erro:
            print(f"Erro: {erro}", file=sys.stderr)


def principal(argumentos: list[str]) -> int:
    analisador = argparse.ArgumentParser(description="Menu para reunir os artefatos gerados pelo iterar.py.")
    analisador.add_argument("--saida", type=Path, default=Path("saida"), help="resultados do iterar.py; padrão: saida")
    analisador.add_argument("--destino", type=Path, default=Path("reunidos"), help="padrão: reunidos")
    opcoes = analisador.parse_args(argumentos)
    saida, destino = opcoes.saida.resolve(), opcoes.destino.resolve()
    try:
        if destino == saida or saida in destino.parents:
            raise ErroUso("O destino não pode ficar dentro da pasta de saída")
        menu(saida, destino)
    except (EOFError, KeyboardInterrupt):
        print("\nEncerrado.")
    except (ErroUso, OSError) as erro:
        print(f"Erro: {erro}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    for fluxo in (sys.stdout, sys.stderr):
        fluxo.reconfigure(errors="replace")
    sys.exit(principal(sys.argv[1:]))
