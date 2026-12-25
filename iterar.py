from __future__ import annotations

import argparse
import csv
import hashlib
import io
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import zipfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from fnmatch import fnmatch
from itertools import islice
from pathlib import Path

CAMPOS_CONTROLE = ("linha", "assinatura", "situacao", "segundos", "finalizado_em", "mensagem")
CONCLUIDA = "concluida"
CONCLUIDA_COM_AVISO = "concluida_com_aviso"
ERRO = "erro"
MARCADOR = "assinatura.txt"
AMOSTRA_DELIMITADOR = 50
DELIMITADORES = (",", ";", "\t")
CAMPO_CONTEXTO = re.compile(r"(\\?)\{\{([^{}\n]+)\}\}")
FORMATO_ARQUIVO = "arquivo"
COTA_INDIVIDUAL = re.compile(r"individual quota reached", re.IGNORECASE)
CAPACIDADE_ESGOTADA = re.compile(r"resource_exhausted|exhausted your capacity", re.IGNORECASE)
RENOVACAO_COTA = re.compile(r"(?:reset|renova)\w*\D{0,30}?((?:\d+[dhms])+)", re.IGNORECASE)
UNIDADES_TEMPO = {"d": "days", "h": "hours", "m": "minutes", "s": "seconds"}
ESPERA_CURTA_COTA = timedelta(minutes=1)
NOMES_RESERVADOS = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)", re.IGNORECASE)
LIMITE_COMANDO_WINDOWS = 32_766
LIMITE_ARGUMENTO_POSIX = 131_071
ESPERA_INICIAL = 5.0
FOLGA_ENCERRAMENTO = 30
INTERVALO_VERIFICACAO = 0.5


class ErroUso(Exception):
    pass


@dataclass(frozen=True)
class Linha:
    nome: str
    numero: int
    campos: tuple[tuple[str, str], ...]
    colunas: tuple[str, ...]


@dataclass(frozen=True)
class Tarefa:
    nome: str
    prompt: str
    comando: tuple[str, ...]
    assinatura: str


@dataclass(frozen=True)
class Resultado:
    tarefa: Tarefa
    situacao: str
    segundos: float
    mensagem: str
    cota: str


def texto_celula(valor: object) -> str:
    if valor is None:
        return ""
    if isinstance(valor, float) and valor.is_integer():
        return str(int(valor))
    if isinstance(valor, (date, datetime)):
        return valor.isoformat()
    return str(valor).strip()


def ler_csv(caminho: Path) -> list[list[str]]:
    conteudo = caminho.read_bytes()
    try:
        texto = conteudo.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = conteudo.decode("cp1252", errors="replace")

    def ler(delimitador: str) -> Iterator[list[str]]:
        return csv.reader(io.StringIO(texto, newline=""), delimiter=delimitador)

    def adequacao(delimitador: str) -> tuple[int, int]:
        tamanhos = [len(registro) for registro in islice(ler(delimitador), AMOSTRA_DELIMITADOR) if registro]
        colunas = tamanhos[0] if tamanhos else 0
        return (tamanhos[1:].count(colunas) if colunas > 1 else 0), colunas

    try:
        delimitador = max(DELIMITADORES, key=adequacao)
        return [[texto_celula(valor) for valor in registro] for registro in ler(delimitador)]
    except csv.Error as erro:
        raise ErroUso(f"Planilha CSV inválida: {erro}") from erro


def ler_xlsx(caminho: Path) -> list[list[str]]:
    try:
        from openpyxl import load_workbook
    except ImportError as erro:
        raise ErroUso("Para ler .xlsx, instale a dependência opcional: pip install openpyxl") from erro
    try:
        pasta_trabalho = load_workbook(caminho, read_only=True, data_only=True)
    except (zipfile.BadZipFile, KeyError, ValueError) as erro:
        raise ErroUso(f"Arquivo .xlsx inválido: {caminho}") from erro
    try:
        registros = pasta_trabalho.worksheets[0].iter_rows(values_only=True)
        return [[texto_celula(valor) for valor in registro] for registro in registros]
    finally:
        pasta_trabalho.close()


def nome_pasta(identificador: str, numero: int) -> str:
    nome = re.sub(r"[^\w-]+", "_", identificador).strip("_-")[:80]
    if not nome:
        return f"linha_{numero:04d}"
    return f"id_{nome}" if NOMES_RESERVADOS.fullmatch(nome) else nome


def nome_arquivo(texto: str, linha: Linha) -> str:
    decomposto = unicodedata.normalize("NFKD", texto.casefold())
    sem_acentos = "".join(letra for letra in decomposto if not unicodedata.combining(letra))
    nome = re.sub(r"[\W_]+", "_", sem_acentos).strip("_")[:80].rstrip("_") or linha.nome
    return f"arquivo_{nome}" if NOMES_RESERVADOS.fullmatch(nome) else nome


def ler_planilha(caminho: Path) -> list[Linha]:
    if not caminho.is_file():
        raise ErroUso(f"Planilha não encontrada: {caminho}")
    leitores = {".csv": ler_csv, ".tsv": ler_csv, ".xlsx": ler_xlsx}
    leitor = leitores.get(caminho.suffix.lower())
    if leitor is None:
        raise ErroUso(f"Formato não suportado: {caminho.suffix or 'sem extensão'}. Use .csv, .tsv ou .xlsx")
    registros = leitor(caminho)
    if not registros or not any(registros[0]):
        raise ErroUso("A primeira linha da planilha precisa conter os nomes das colunas")

    cabecalho = [nome or f"coluna_{posicao}" for posicao, nome in enumerate(registros[0], 1)]
    chaves = [nome.casefold() for nome in cabecalho]
    if len(set(chaves)) != len(chaves):
        raise ErroUso("A planilha tem colunas com nomes repetidos")
    coluna_id = chaves.index("id") if "id" in chaves else None

    linhas: list[Linha] = []
    nomes: dict[str, int] = {}
    for numero, registro in enumerate(registros[1:], 2):
        if not any(registro):
            continue
        if any(registro[len(cabecalho):]):
            raise ErroUso(f"A linha {numero} tem mais valores do que o cabeçalho")
        identificador = registro[coluna_id] if coluna_id is not None and coluna_id < len(registro) else ""
        nome = nome_pasta(identificador, numero)
        anterior = nomes.setdefault(nome.casefold(), numero)
        if anterior != numero:
            raise ErroUso(f"As linhas {anterior} e {numero} usam o mesmo identificador: {nome}")
        campos = tuple((coluna, valor) for coluna, valor in zip(cabecalho, registro, strict=False) if valor)
        linhas.append(Linha(nome, numero, campos, tuple(cabecalho)))
    return linhas


def ler_contexto(caminho: Path) -> str:
    if not caminho.is_file():
        raise ErroUso(f"Contexto não encontrado: {caminho}. Copie contexto.exemplo.md para contexto.md e edite")
    contexto = caminho.read_text(encoding="utf-8-sig").strip()
    if not contexto:
        raise ErroUso(f"O arquivo de contexto está vazio: {caminho}")
    return contexto


def localizar_agy() -> list[str]:
    caminho = shutil.which("agy")
    if caminho is None:
        raise ErroUso("Comando agy não encontrado no PATH. Instale o Antigravity CLI")
    if Path(caminho).suffix.lower() in {".cmd", ".bat"}:
        raise ErroUso("O agy encontrado é um script .cmd/.bat, que não recebe o conteúdo da planilha com segurança")
    return [caminho]


def preencher_contexto(contexto: str, linha: Linha) -> str:
    colunas = {coluna.casefold() for coluna in linha.colunas}
    valores = {coluna.casefold(): valor for coluna, valor in linha.campos}

    def substituir(campo: re.Match[str]) -> str:
        escape, conteudo = campo.groups()
        if escape:
            return campo[0][1:]
        coluna = conteudo.strip().casefold()
        if coluna in colunas:
            return valores.get(coluna, "")
        coluna, _, formato = (parte.strip() for parte in coluna.rpartition(":"))
        if coluna in colunas and formato == FORMATO_ARQUIVO:
            return nome_arquivo(valores.get(coluna, ""), linha)
        raise ErroUso(
            f"O campo {campo[0]} do contexto não corresponde a nenhuma coluna. Colunas: {', '.join(linha.colunas)}. "
            f"Para manter o texto literal, escreva \\{campo[0]}"
        )

    return CAMPO_CONTEXTO.sub(substituir, contexto)


def montar_prompt(contexto: str, linha: Linha) -> str:
    dados = "\n".join(f"{coluna}: {valor}" for coluna, valor in linha.campos)
    return f"{preencher_contexto(contexto, linha)}\n\n---\n\nDados do item:\n{dados}"


def excede_limite(comando: tuple[str, ...]) -> bool:
    if os.name == "nt":
        return len(subprocess.list2cmdline(comando).encode("utf-16-le")) // 2 > LIMITE_COMANDO_WINDOWS
    return max(len(argumento.encode()) for argumento in comando) > LIMITE_ARGUMENTO_POSIX


def montar_tarefa(
    agy: list[str], contexto: str, linha: Linha, modelo: str | None, tempo_limite: int, extras: list[str]
) -> Tarefa:
    prompt = montar_prompt(contexto, linha)
    opcoes = [*(["--model", modelo] if modelo else []), *extras]
    comando = (*agy, f"-p={prompt}", "--print-timeout", f"{tempo_limite}s", "--disable-slash-commands", *opcoes)
    if "\0" in prompt:
        raise ErroUso(f"A linha {linha.numero} ou o contexto contém um caractere nulo")
    if excede_limite(comando):
        raise ErroUso(f"Contexto e linha {linha.numero} somados excedem o tamanho aceito pelo sistema operacional")
    assinatura = hashlib.sha256("\0".join([prompt, *opcoes]).encode()).hexdigest()[:16]
    return Tarefa(linha.nome, prompt, comando, assinatura)


def aviso_cota(mensagem: str) -> str:
    individual = COTA_INDIVIDUAL.search(mensagem)
    if not individual and not CAPACIDADE_ESGOTADA.search(mensagem):
        return ""
    renovacao = RENOVACAO_COTA.search(mensagem)
    if renovacao is None:
        return "Cota esgotada" if individual else ""
    partes = re.findall(r"(\d+)([dhms])", renovacao[1].lower())
    espera = timedelta(**{UNIDADES_TEMPO[unidade]: int(valor) for valor, unidade in partes})
    if not individual and espera < ESPERA_CURTA_COTA:
        return ""
    return f"Cota esgotada; renovação em {renovacao[1]}, por volta de {datetime.now() + espera:%d/%m %H:%M}"


def encerrar_arvore(processo: subprocess.Popen[bytes]) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(processo.pid)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
    else:
        os.killpg(processo.pid, signal.SIGKILL)
    processo.kill()
    processo.wait()


class Execucao:
    def __init__(
        self, raiz: Path, tempo_limite: int, tentativas: int, exigir_arquivo: str | None = None
    ) -> None:
        self.raiz = raiz
        self.tempo_limite = tempo_limite
        self.tentativas = tentativas
        self.exigir_arquivo = exigir_arquivo
        self.parar = threading.Event()
        self.abortar = threading.Event()

    @property
    def caminho_controle(self) -> Path:
        return self.raiz / "controle.csv"

    def pasta(self, tarefa: Tarefa) -> Path:
        return self.raiz / "linhas" / tarefa.nome

    def atende_exigencia(self, arquivos: Path) -> bool:
        if self.exigir_arquivo is None:
            return True
        padrao = self.exigir_arquivo.casefold()
        return any(
            fnmatch(caminho.name.casefold(), padrao) and caminho.is_file() and caminho.stat().st_size
            for caminho in arquivos.rglob("*")
        )

    def pendentes(self, tarefas: list[Tarefa]) -> list[Tarefa]:
        def concluida(tarefa: Tarefa) -> bool:
            pasta = self.pasta(tarefa)
            try:
                assinatura = (pasta / MARCADOR).read_text(encoding="utf-8")
            except FileNotFoundError:
                return False
            return assinatura == tarefa.assinatura and self.atende_exigencia(pasta / "arquivos")

        return [tarefa for tarefa in tarefas if not concluida(tarefa)]

    def preparar_pasta(self, tarefa: Tarefa) -> Path:
        pasta = self.pasta(tarefa)
        arquivos = pasta / "arquivos"
        if (pasta / "resposta.txt").exists() or (arquivos.is_dir() and any(arquivos.iterdir())):
            anteriores = self.raiz / "anteriores"
            anteriores.mkdir(exist_ok=True)
            pasta.rename(anteriores / f"{tarefa.nome}_{datetime.now():%Y%m%d_%H%M%S_%f}")
        arquivos.mkdir(parents=True, exist_ok=True)
        for nome in (MARCADOR, "avisos.txt"):
            (pasta / nome).unlink(missing_ok=True)
        return pasta

    def chamar(self, comando: tuple[str, ...], pasta: Path) -> tuple[int | None, str, str]:
        with tempfile.TemporaryFile() as saida, tempfile.TemporaryFile() as diagnostico:
            processo = subprocess.Popen(
                comando, cwd=pasta, stdin=subprocess.DEVNULL, stdout=saida, stderr=diagnostico,
                start_new_session=True,
            )
            prazo = time.monotonic() + self.tempo_limite + FOLGA_ENCERRAMENTO
            codigo: int | None = None
            while codigo is None:
                try:
                    codigo = processo.wait(INTERVALO_VERIFICACAO)
                except subprocess.TimeoutExpired:
                    if self.abortar.is_set() or time.monotonic() > prazo:
                        encerrar_arvore(processo)
                        break
            textos = []
            for arquivo in (saida, diagnostico):
                arquivo.seek(0)
                textos.append(arquivo.read().decode("utf-8", errors="replace").replace("\r\n", "\n").strip())
            return codigo, textos[0], textos[1]

    def tentar(self, tarefa: Tarefa) -> tuple[str, str]:
        pasta = self.preparar_pasta(tarefa)
        arquivos = pasta / "arquivos"
        codigo, resposta, diagnostico = self.chamar(tarefa.comando, arquivos)
        if self.abortar.is_set():
            return ERRO, "interrompida"
        vazia = not resposta and not any(arquivos.iterdir())
        atende = self.atende_exigencia(arquivos)
        if codigo == 0 and not vazia and atende:
            (pasta / "resposta.txt").write_text(resposta + "\n", encoding="utf-8")
            if diagnostico:
                (pasta / "avisos.txt").write_text(diagnostico + "\n", encoding="utf-8")
            (pasta / MARCADOR).write_text(tarefa.assinatura, encoding="utf-8")
            return (CONCLUIDA_COM_AVISO if diagnostico else CONCLUIDA), diagnostico
        if codigo is None:
            motivo = "o agy não encerrou dentro do tempo limite"
        elif codigo == 0:
            motivo = (
                "o agy terminou sem resposta e sem arquivos" if atende
                else f"o agy terminou sem criar arquivo no padrão {self.exigir_arquivo}"
            )
        else:
            motivo = f"o agy saiu com código {codigo}"
        detalhes = "\n".join(parte for parte in (motivo, diagnostico, resposta) if parte)
        (pasta / "avisos.txt").write_text(detalhes + "\n", encoding="utf-8")
        return ERRO, detalhes

    def processar(self, tarefa: Tarefa) -> Resultado | None:
        inicio = time.monotonic()
        situacao, mensagem, cota = ERRO, "", ""
        for tentativa in range(self.tentativas):
            if tentativa:
                self.parar.wait(ESPERA_INICIAL * 2 ** (tentativa - 1) * random.uniform(1, 1.5))
            if self.parar.is_set():
                if not tentativa:
                    return None
                break
            try:
                situacao, mensagem = self.tentar(tarefa)
            except OSError as erro:
                situacao, mensagem = ERRO, str(erro)
            if situacao != ERRO:
                break
            cota = aviso_cota(mensagem)
            if cota:
                self.parar.set()
                break
        if situacao == ERRO and self.abortar.is_set():
            return None
        resumo = " ".join(mensagem.split())[:300]
        return Resultado(tarefa, situacao, round(time.monotonic() - inicio, 1), resumo, cota)

    def executar(self, tarefas: list[Tarefa], paralelo: int, max_falhas: int) -> int:
        self.raiz.mkdir(parents=True, exist_ok=True)
        novo = not self.caminho_controle.exists() or not self.caminho_controle.stat().st_size
        contagem = dict.fromkeys((CONCLUIDA, CONCLUIDA_COM_AVISO, ERRO), 0)
        falhas_seguidas = 0
        cota = ""
        interrompida = False
        with self.caminho_controle.open("a", encoding="utf-8-sig" if novo else "utf-8", newline="") as arquivo:
            controle = csv.writer(arquivo)
            if novo:
                controle.writerow(CAMPOS_CONTROLE)
                arquivo.flush()
            with ThreadPoolExecutor(paralelo) as executor:
                futuros = [executor.submit(self.processar, tarefa) for tarefa in tarefas]
                try:
                    for futuro in as_completed(futuros):
                        resultado = futuro.result()
                        if resultado is None:
                            continue
                        controle.writerow((
                            resultado.tarefa.nome, resultado.tarefa.assinatura, resultado.situacao,
                            resultado.segundos, f"{datetime.now():%Y-%m-%d %H:%M:%S}", resultado.mensagem,
                        ))
                        arquivo.flush()
                        contagem[resultado.situacao] += 1
                        posicao = sum(contagem.values())
                        detalhe = f" | {resultado.mensagem}" if resultado.mensagem else ""
                        print(
                            f"[{posicao}/{len(tarefas)}] {resultado.tarefa.nome}: {resultado.situacao} "
                            f"({resultado.segundos}s){detalhe}",
                            flush=True,
                        )
                        if resultado.cota and not cota:
                            cota = resultado.cota
                            print("Cota esgotada; aguardando chamadas ativas.", file=sys.stderr)
                        falhas_seguidas = falhas_seguidas + 1 if resultado.situacao == ERRO else 0
                        if max_falhas and falhas_seguidas >= max_falhas and not self.parar.is_set():
                            print(
                                f"Parando após {falhas_seguidas} falhas seguidas; aguardando chamadas ativas.",
                                file=sys.stderr,
                            )
                            self.parar.set()
                except KeyboardInterrupt:
                    interrompida = True
                    self.abortar.set()
                    print("Interrompendo; rode o mesmo comando para continuar.", file=sys.stderr)
                finally:
                    self.parar.set()

        restantes = len(tarefas) - sum(contagem.values())
        print(
            f"Concluídas: {contagem[CONCLUIDA]} | com aviso: {contagem[CONCLUIDA_COM_AVISO]} | "
            f"erros: {contagem[ERRO]} | não executadas: {restantes}"
        )
        print(f"Resultados em: {self.raiz}")
        if cota:
            print(f"{cota}. Depois disso, rode o mesmo comando para continuar.")
        if interrompida:
            return 130
        return 1 if contagem[ERRO] or restantes else 0


def inteiro_minimo(minimo: int):
    def converter(valor: str) -> int:
        numero = int(valor)
        if numero < minimo:
            raise argparse.ArgumentTypeError(f"o valor mínimo é {minimo}")
        return numero

    return converter


def criar_analisador() -> argparse.ArgumentParser:
    analisador = argparse.ArgumentParser(
        description="Executa o Antigravity CLI (agy -p) uma vez para cada linha de uma planilha.",
        epilog="Argumentos depois de -- são repassados ao agy.",
    )
    analisador.add_argument("planilha", type=Path, help="arquivo .csv, .tsv ou .xlsx")
    analisador.add_argument("--contexto", type=Path, default=Path("contexto.md"), help="padrão: contexto.md")
    analisador.add_argument("--saida", type=Path, default=Path("saida"), help="padrão: saida")
    analisador.add_argument("--modelo", help="modelo do agy; liste com: agy models")
    analisador.add_argument("--paralelo", type=inteiro_minimo(1), default=3, help="chamadas simultâneas; padrão: 3")
    analisador.add_argument(
        "--tempo-limite", type=inteiro_minimo(1), default=300, help="segundos por chamada; padrão: 300"
    )
    analisador.add_argument("--tentativas", type=inteiro_minimo(1), default=3, help="por linha; padrão: 3")
    analisador.add_argument(
        "--max-falhas", type=inteiro_minimo(0), default=5, help="linhas com erro em sequência até parar; 0 desativa"
    )
    analisador.add_argument(
        "--exigir-arquivo", metavar="PADRAO", help='trata como erro a linha sem arquivo no padrão; exemplo: "*.png"'
    )
    analisador.add_argument("--limite", type=inteiro_minimo(1), help="máximo de linhas pendentes nesta execução")
    analisador.add_argument("--simular", action="store_true", help="mostra os prompts sem chamar o agy")
    return analisador


def principal(argumentos: list[str]) -> int:
    corte = argumentos.index("--") if "--" in argumentos else len(argumentos)
    extras = argumentos[corte + 1:]
    opcoes = criar_analisador().parse_args(argumentos[:corte])
    try:
        contexto = ler_contexto(opcoes.contexto)
        linhas = ler_planilha(opcoes.planilha)
        agy = ["agy"] if opcoes.simular else localizar_agy()
        tarefas = [
            montar_tarefa(agy, contexto, linha, opcoes.modelo, opcoes.tempo_limite, extras) for linha in linhas
        ]
        execucao = Execucao(
            (opcoes.saida / opcoes.planilha.stem).resolve(), opcoes.tempo_limite, opcoes.tentativas,
            opcoes.exigir_arquivo,
        )
        pendentes = execucao.pendentes(tarefas)
        print(f"Linhas: {len(tarefas)} | já concluídas: {len(tarefas) - len(pendentes)}")
        pendentes = pendentes[:opcoes.limite]
        if opcoes.simular:
            for tarefa in pendentes:
                print(f"\n===== {tarefa.nome} =====\n{tarefa.prompt}")
            return 0
        if not pendentes:
            return 0
        return execucao.executar(pendentes, opcoes.paralelo, opcoes.max_falhas)
    except (ErroUso, OSError, UnicodeDecodeError) as erro:
        print(f"Erro: {erro}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    for fluxo in (sys.stdout, sys.stderr):
        fluxo.reconfigure(errors="replace")
    sys.exit(principal(sys.argv[1:]))
