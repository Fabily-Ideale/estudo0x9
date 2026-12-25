import contextlib
import csv
import importlib.util
import io
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import iterar

SIMULADO = Path(__file__).with_name("agy_simulado.py")


class CasoBase(unittest.TestCase):
    def setUp(self) -> None:
        temporario = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporario.cleanup)
        self.pasta = Path(temporario.name)
        self.registro = self.pasta / "chamadas"
        self.contexto = self.pasta / "contexto.md"
        self.contexto.write_text("Contexto global com acentuação", encoding="utf-8")
        self.planilha = self.pasta / "itens.csv"
        self.raiz = self.pasta / "saida" / "itens"
        comando = [sys.executable, str(SIMULADO), str(self.registro)]
        for alvo, valor in (
            ("localizar_agy", lambda: comando), ("ESPERA_INICIAL", 0), ("INTERVALO_VERIFICACAO", 0.05)
        ):
            substituto = mock.patch.object(iterar, alvo, valor)
            substituto.start()
            self.addCleanup(substituto.stop)

    def escrever(self, texto: str, codificacao: str = "utf-8") -> None:
        self.planilha.write_bytes(texto.encode(codificacao))

    def rodar(self, *opcoes: str) -> tuple[int, str, str]:
        saida, erros = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(saida), contextlib.redirect_stderr(erros):
            codigo = iterar.principal([
                str(self.planilha), "--contexto", str(self.contexto), "--saida", str(self.pasta / "saida"), *opcoes
            ])
        return codigo, saida.getvalue(), erros.getvalue()

    def chamadas(self) -> int:
        return len(list(self.registro.iterdir())) if self.registro.exists() else 0

    def controle(self) -> list[dict[str, str]]:
        with (self.raiz / "controle.csv").open(encoding="utf-8-sig", newline="") as arquivo:
            return list(csv.DictReader(arquivo))


class TestePlanilha(CasoBase):
    def test_detecta_delimitadores_e_codificacoes(self) -> None:
        for delimitador in (",", ";", "\t"):
            for codificacao in ("utf-8", "utf-8-sig", "cp1252"):
                with self.subTest(delimitador=delimitador, codificacao=codificacao):
                    self.escrever(f"id{delimitador}ação\r\na{delimitador}é\r\n", codificacao)
                    linhas = iterar.ler_planilha(self.planilha)
                    self.assertEqual(linhas[0].campos, (("id", "a"), ("ação", "é")))

    def test_prefere_delimitador_consistente(self) -> None:
        self.escrever("id;cor, tamanho, peso\na;azul\n")
        self.assertEqual(iterar.ler_planilha(self.planilha)[0].campos, (("id", "a"), ("cor, tamanho, peso", "azul")))

    def test_rejeita_celula_gigante_e_xlsx_falso(self) -> None:
        self.escrever("id\n" + "x" * 140_000 + "\n")
        self.assertEqual(self.rodar()[0], 2)
        if importlib.util.find_spec("openpyxl") is None:
            self.skipTest("openpyxl não instalado")
        self.planilha = self.pasta / "itens.xlsx"
        self.escrever("id\na\n")
        self.assertEqual(self.rodar()[0], 2)

    def test_usa_numero_da_linha_sem_id_e_ignora_linhas_vazias(self) -> None:
        self.escrever('nome,texto\n\na,"duas\nlinhas"\n,\nb\n')
        linhas = iterar.ler_planilha(self.planilha)
        self.assertEqual([linha.nome for linha in linhas], ["linha_0003", "linha_0005"])
        self.assertEqual(linhas[0].campos[1], ("texto", "duas\nlinhas"))

    def test_nomes_de_pasta_seguros(self) -> None:
        self.assertEqual(iterar.nome_pasta("../../fora", 2), "fora")
        self.assertEqual(iterar.nome_pasta("..", 2), "linha_0002")
        self.assertEqual(iterar.nome_pasta("CON", 2), "id_CON")
        self.assertEqual(iterar.nome_pasta("foto 1/2", 2), "foto_1_2")

    def test_rejeita_planilhas_invalidas(self) -> None:
        for texto in ("", "a,A\n1,2\n", "a\n1,2\n", "id,b\nx,1\nX,2\n"):
            with self.subTest(texto=texto):
                self.escrever(texto)
                self.assertEqual(self.rodar()[0], 2)
        self.assertEqual(self.chamadas(), 0)

    def test_le_xlsx(self) -> None:
        try:
            from openpyxl import Workbook
        except ImportError:
            self.skipTest("openpyxl não instalado")
        caminho = self.pasta / "itens.xlsx"
        pasta_trabalho = Workbook()
        pasta_trabalho.active.append(["id", "quantidade", "nota"])
        pasta_trabalho.active.append(["a", 2.0, None])
        pasta_trabalho.save(caminho)
        self.assertEqual(iterar.ler_planilha(caminho)[0].campos, (("id", "a"), ("quantidade", "2")))


class TesteContexto(CasoBase):
    def preencher(self, contexto: str) -> str:
        return iterar.preencher_contexto(contexto, iterar.ler_planilha(self.planilha)[0])

    def test_preenche_valor_e_nome_de_arquivo(self) -> None:
        self.escrever("Serviço,Preço: final,vazio\nCâmeras & Cabos (Hora),10,\n")
        self.assertEqual(
            self.preencher("{{Serviço}}|{{ serviço : arquivo }}.png|{{Preço: final}}|{{vazio}}|{{vazio:arquivo}}"),
            "Câmeras & Cabos (Hora)|cameras_cabos_hora.png|10||linha_0002",
        )

    def test_nome_de_arquivo_seguro(self) -> None:
        casos = (("../../fora", "fora"), ("???", "linha_0002"), ("CON", "arquivo_con"), ("Тест", "тест"))
        for valor, esperado in casos:
            with self.subTest(valor=valor):
                self.escrever(f"nome,b\n{valor},x\n")
                self.assertEqual(self.preencher("{{nome:arquivo}}"), esperado)

    def test_mantem_literal_e_nao_expande_celulas(self) -> None:
        self.escrever("nome,outro\n{{outro}},x\n")
        self.assertEqual(self.preencher(r"\{{nome}} {{nome}} {unico} {{}}"), "{{nome}} {{outro}} {unico} {{}}")

    def test_campo_desconhecido_falha_antes_de_chamar(self) -> None:
        self.escrever("nome\na\n")
        for campo in ("{{TITULO}}", "{{nome:outro}}", "{{TITULO:arquivo}}"):
            with self.subTest(campo=campo):
                self.contexto.write_text(f"Use {campo}", encoding="utf-8")
                codigo, _, erros = self.rodar()
                self.assertEqual(codigo, 2)
                self.assertIn(campo, erros)
        self.assertEqual(self.chamadas(), 0)


class TesteExigencia(CasoBase):
    def test_linha_sem_arquivo_vira_erro_e_continua_pendente(self) -> None:
        self.escrever("id,acao\na,arquivo\nb,ok\n")
        opcoes = ("--exigir-arquivo", "*.BIN", "--tentativas", "1")
        self.assertEqual(self.rodar(*opcoes)[0], 1)
        situacoes = {registro["linha"]: registro["situacao"] for registro in self.controle()}
        self.assertEqual(situacoes, {"a": "concluida", "b": "erro"})
        self.assertIn("*.BIN", (self.raiz / "linhas" / "b" / "avisos.txt").read_text(encoding="utf-8"))
        self.rodar(*opcoes)
        self.assertEqual(self.chamadas(), 3)

    def test_padrao_diferente_nao_atende(self) -> None:
        self.escrever("id,acao\na,arquivo\n")
        self.assertEqual(self.rodar("--exigir-arquivo", "*.png", "--tentativas", "1")[0], 1)

    def test_reabre_concluida_sem_arquivo_e_preserva_resposta(self) -> None:
        self.escrever("id,acao\na,arquivo\nb,ok\n")
        self.assertEqual(self.rodar()[0], 0)
        self.assertEqual(self.rodar("--exigir-arquivo", "*.bin", "--tentativas", "1")[0], 1)
        self.assertEqual(self.chamadas(), 3)
        anterior = next((self.raiz / "anteriores").iterdir())
        self.assertTrue((anterior / "resposta.txt").is_file())


class TesteCota(CasoBase):
    def test_reconhece_mensagens(self) -> None:
        for mensagem, renovacao in (
            ("Individual quota reached. Please upgrade your subscription. Resets in 3h58m1s. AGY_ERROR", "3h58m1s"),
            ("You have exhausted your capacity on this model. Your quota will reset after 2h15m25s.", "2h15m25s"),
            ("RESOURCE_EXHAUSTED / HTTP 429, com previsão de renovação da cota em ~2h20m", "2h20m"),
        ):
            with self.subTest(mensagem=mensagem):
                self.assertIn(f"renovação em {renovacao}, por volta de", iterar.aviso_cota(mensagem))
        self.assertEqual(iterar.aviso_cota("Individual quota reached."), "Cota esgotada")
        for mensagem in ("", "falha de rede", "RESOURCE_EXHAUSTED (code 429)", "RESOURCE_EXHAUSTED: resets in 30s"):
            with self.subTest(mensagem=mensagem):
                self.assertEqual(iterar.aviso_cota(mensagem), "")

    def test_para_na_primeira_linha_sem_repetir(self) -> None:
        self.escrever("id,acao\n" + "".join(f"i{n},cota\n" for n in range(8)))
        codigo, tela, _ = self.rodar("--paralelo", "1")
        self.assertEqual(codigo, 1)
        self.assertEqual(self.chamadas(), 1)
        self.assertIn("renovação em 3h58m1s", tela)
        self.assertIn("não executadas: 7", tela)
        self.assertEqual([registro["situacao"] for registro in self.controle()], ["erro"])

    def test_preserva_chamada_em_andamento(self) -> None:
        self.escrever("id,acao\na,demorado\nb,cota\nc,ok\n")
        self.rodar("--paralelo", "2")
        situacoes = {registro["linha"]: registro["situacao"] for registro in self.controle()}
        self.assertEqual(situacoes, {"a": "concluida", "b": "erro"})

    def test_detecta_cota_relatada_na_resposta(self) -> None:
        self.escrever("id,acao\na,imagem_sem_cota\nb,arquivo\n")
        codigo, tela, _ = self.rodar("--paralelo", "1", "--exigir-arquivo", "*.bin")
        self.assertEqual((codigo, self.chamadas()), (1, 1))
        self.assertIn("renovação em 2h15m25s", tela)

    def test_limite_curto_e_repetido(self) -> None:
        self.escrever("id,acao\na,limite_curto\n")
        self.assertEqual(self.rodar()[0], 0)
        self.assertEqual(self.chamadas(), 2)


class TesteExecucao(CasoBase):
    def test_grava_resposta_e_retoma_sem_repetir(self) -> None:
        self.escrever('id,texto\na,"ação ""x"" 100% & <y>"\nb,dois\n')
        self.assertEqual(self.rodar()[0], 0)
        resposta = (self.raiz / "linhas" / "a" / "resposta.txt").read_text(encoding="utf-8")
        self.assertEqual(resposta, 'id: a\ntexto: ação "x" 100% & <y>\n')
        self.assertEqual(self.rodar()[0], 0)
        self.assertEqual(self.chamadas(), 2)

    def test_refaz_somente_linha_alterada_e_preserva_anterior(self) -> None:
        self.escrever("id,texto\na,um\nb,dois\n")
        self.rodar()
        self.escrever("id,texto\na,um\nb,novo\n")
        self.rodar()
        self.assertEqual(self.chamadas(), 3)
        anteriores = list((self.raiz / "anteriores").iterdir())
        self.assertEqual(len(anteriores), 1)
        self.assertIn("dois", (anteriores[0] / "resposta.txt").read_text(encoding="utf-8"))

    def test_refaz_quando_contexto_modelo_ou_extras_mudam(self) -> None:
        self.escrever("id\na\n")
        self.rodar()
        self.rodar("--modelo", "outro")
        self.rodar("--modelo", "outro", "--", "--effort", "low")
        self.contexto.write_text("Outro contexto", encoding="utf-8")
        self.rodar("--modelo", "outro", "--", "--effort", "low")
        self.assertEqual(self.chamadas(), 4)

    def test_preserva_arquivo_binario_sem_texto(self) -> None:
        self.escrever("id,acao\na,arquivo\n")
        self.assertEqual(self.rodar()[0], 0)
        arquivo = self.raiz / "linhas" / "a" / "arquivos" / "imagem.bin"
        self.assertEqual(arquivo.read_bytes(), b"\x89\x00\xff")

    def test_repete_falha_temporaria(self) -> None:
        self.escrever("id,acao\na,instavel\n")
        self.assertEqual(self.rodar()[0], 0)
        self.assertEqual(self.chamadas(), 2)
        self.assertFalse((self.raiz / "linhas" / "a" / "arquivos" / "parcial.bin").exists())

    def test_registra_aviso_erro_e_resposta_vazia(self) -> None:
        self.escrever("id,acao\na,aviso\nb,falhar\nc,vazio\nd,ok\n")
        self.assertEqual(self.rodar("--tentativas", "1")[0], 1)
        situacoes = {registro["linha"]: registro["situacao"] for registro in self.controle()}
        self.assertEqual(situacoes, {"a": "concluida_com_aviso", "b": "erro", "c": "erro", "d": "concluida"})
        self.rodar("--tentativas", "1")
        self.assertEqual(self.chamadas(), 6)

    def test_para_apos_falhas_seguidas(self) -> None:
        self.escrever("id,acao\n" + "".join(f"i{n},falhar\n" for n in range(12)))
        codigo, _, erros = self.rodar("--tentativas", "1", "--paralelo", "1", "--max-falhas", "2")
        self.assertEqual(codigo, 1)
        self.assertIn("2 falhas seguidas", erros)
        self.assertLess(self.chamadas(), 12)

    def test_parada_por_falhas_preserva_chamada_em_andamento(self) -> None:
        self.escrever("id,acao\na,demorado\nb,falhar\n")
        self.rodar("--tentativas", "1", "--paralelo", "2", "--max-falhas", "1")
        situacoes = {registro["linha"]: registro["situacao"] for registro in self.controle()}
        self.assertEqual(situacoes, {"a": "concluida", "b": "erro"})

    def test_encerra_chamada_no_tempo_limite(self) -> None:
        self.escrever("id,acao\na,lento\n")
        with mock.patch.object(iterar, "FOLGA_ENCERRAMENTO", 0):
            inicio = time.monotonic()
            codigo, _, _ = self.rodar("--tempo-limite", "1", "--tentativas", "1")
        self.assertEqual(codigo, 1)
        self.assertLess(time.monotonic() - inicio, 10)

    def test_interrupcao_mantem_concluidas(self) -> None:
        self.escrever("id,acao\na,ok\nb,lento\n")
        original = iterar.as_completed

        def interromper(futuros):
            yield next(original(futuros))
            raise KeyboardInterrupt

        with mock.patch.object(iterar, "as_completed", interromper):
            self.assertEqual(self.rodar()[0], 130)
        self.assertEqual([registro["linha"] for registro in self.controle()], ["a"])

    def test_interrupcao_nao_reaproveita_conclusao_anterior(self) -> None:
        self.escrever("id,acao\na,demorado\n")
        self.rodar()
        original = self.contexto.read_text(encoding="utf-8")
        self.contexto.write_text("Outro contexto", encoding="utf-8")

        def interromper(futuros):
            while self.chamadas() < 2:
                time.sleep(0.02)
            raise KeyboardInterrupt

        with mock.patch.object(iterar, "as_completed", interromper):
            self.assertEqual(self.rodar()[0], 130)
        self.contexto.write_text(original, encoding="utf-8")
        self.assertEqual(self.rodar()[0], 0)
        self.assertEqual(self.chamadas(), 3)
        self.assertTrue((self.raiz / "linhas" / "a" / "resposta.txt").is_file())

    def test_refaz_linha_com_pasta_apagada(self) -> None:
        self.escrever("id\na\n")
        self.rodar()
        shutil.rmtree(self.raiz / "linhas" / "a")
        self.assertEqual(self.rodar()[0], 0)
        self.assertEqual(self.chamadas(), 2)

    def test_controle_editado_nao_afeta_retomada(self) -> None:
        self.escrever("id\na\n")
        self.rodar()
        for conteudo in ("linha;situacao\na;erro\n", ""):
            (self.raiz / "controle.csv").write_text(conteudo, encoding="utf-8")
            self.assertEqual(self.rodar()[0], 0)
        self.assertEqual(self.chamadas(), 1)

    def test_limite_e_simulacao(self) -> None:
        self.escrever("id\na\nb\nc\n")
        codigo, saida, _ = self.rodar("--simular", "--limite", "1")
        self.assertEqual(codigo, 0)
        self.assertIn("Contexto global com acentuação\n\n---\n\nDados do item:\nid: a", saida)
        self.assertFalse((self.pasta / "saida").exists())
        self.rodar("--limite", "2")
        self.assertEqual(self.chamadas(), 2)

    def test_rejeita_contexto_ausente_ou_grande(self) -> None:
        self.escrever("id\na\n")
        self.contexto.write_text("x" * 140_000, encoding="utf-8")
        self.assertEqual(self.rodar()[0], 2)
        self.contexto.unlink()
        self.assertEqual(self.rodar()[0], 2)
        self.assertEqual(self.chamadas(), 0)


class TesteLocalizacao(unittest.TestCase):
    def test_rejeita_script_de_lote(self) -> None:
        for caminho in (None, os.path.join("x", "agy.cmd")):
            with self.subTest(caminho=caminho), mock.patch("shutil.which", return_value=caminho):
                with self.assertRaises(iterar.ErroUso):
                    iterar.localizar_agy()


if __name__ == "__main__":
    unittest.main()
