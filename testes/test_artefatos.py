import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import artefatos


class TesteArtefatos(unittest.TestCase):
    def setUp(self) -> None:
        temporario = tempfile.TemporaryDirectory()
        self.addCleanup(temporario.cleanup)
        self.raiz = Path(temporario.name).resolve()
        self.saida = self.raiz / "saida"
        self.destino = self.raiz / "reunidos"

    def criar_linha(
        self, nome: str, arquivos: dict[str, bytes], texto: str = "", concluida: bool = True, planilha: str = "itens"
    ) -> None:
        pasta = self.saida / planilha / "linhas" / nome
        (pasta / "arquivos").mkdir(parents=True)
        for caminho, conteudo in arquivos.items():
            (pasta / "arquivos" / caminho).parent.mkdir(parents=True, exist_ok=True)
            (pasta / "arquivos" / caminho).write_bytes(conteudo)
        (pasta / "resposta.txt").write_text(texto + "\n", encoding="utf-8")
        if concluida:
            (pasta / "assinatura.txt").write_text("x", encoding="utf-8")

    def rodar(self, *respostas: str) -> tuple[int, str, str]:
        tela, erros = io.StringIO(), io.StringIO()
        with (
            mock.patch("builtins.input", side_effect=[*respostas, EOFError]),
            contextlib.redirect_stdout(tela),
            contextlib.redirect_stderr(erros),
        ):
            codigo = artefatos.principal(["--saida", str(self.saida), "--destino", str(self.destino)])
        return codigo, tela.getvalue(), erros.getvalue()

    def reunidos(self, tipo: str = "arquivos", planilha: str = "itens") -> dict[str, bytes]:
        pasta = self.destino / planilha / tipo
        return {
            caminho.relative_to(pasta).as_posix(): caminho.read_bytes()
            for caminho in pasta.rglob("*") if caminho.is_file()
        }

    def test_junta_arquivos_e_mantem_originais(self) -> None:
        self.criar_linha("a", {"foto.png": b"\x89\x00", "sub/nota.txt": b"n"})
        self.criar_linha("b", {"outra.png": b"o"})
        self.assertEqual(self.rodar("1", "0")[0], 0)
        self.assertEqual(self.reunidos(), {"foto.png": b"\x89\x00", "sub_nota.txt": b"n", "outra.png": b"o"})
        self.assertTrue((self.saida / "itens" / "linhas" / "a" / "arquivos" / "foto.png").is_file())
        self.assertEqual([pasta.name for pasta in (self.destino / "itens").iterdir()], ["arquivos"])

    def test_nomes_repetidos_nao_se_sobrescrevem(self) -> None:
        self.criar_linha("a", {"img.png": b"1"})
        self.criar_linha("b", {"IMG.png": b"2", "a_img.png": b"3"})
        self.criar_linha("c", {"s/x.png": b"4", "s_x.png": b"5"})
        self.rodar("1")
        self.assertEqual(self.reunidos(), {
            "a_img_2.png": b"1", "b_IMG.png": b"2", "a_img.png": b"3", "c_s_x.png": b"4", "c_s_x_2.png": b"5"
        })

    def test_junta_textos(self) -> None:
        self.criar_linha("a", {}, "ação")
        self.criar_linha("b", {}, "dois\nlinhas")
        self.criar_linha("c", {"x.png": b"x"})
        _, tela, _ = self.rodar("2")
        consolidado = (self.destino / "itens" / "textos" / artefatos.CONSOLIDADO).read_text(encoding="utf-8")
        self.assertEqual(consolidado, "===== a =====\nação\n\n===== b =====\ndois\nlinhas\n\n")
        self.assertEqual(set(self.reunidos("textos")), {artefatos.CONSOLIDADO, "por_linha/a.txt", "por_linha/b.txt"})
        self.assertIn("sem textos: c", tela)

    def test_informa_linhas_sem_arquivos_e_nao_concluidas(self) -> None:
        self.criar_linha("a", {"x.png": b"x"})
        self.criar_linha("b", {}, "cota esgotada")
        self.criar_linha("c", {"parcial.png": b"p"}, concluida=False)
        _, tela, _ = self.rodar("1")
        self.assertIn("sem arquivos: b", tela)
        self.assertIn("ignoradas: c", tela)
        self.assertEqual(self.reunidos(), {"x.png": b"x"})

    def test_so_substitui_com_confirmacao(self) -> None:
        self.criar_linha("a", {"x.png": b"x"})
        self.rodar("1")
        extra = self.destino / "itens" / "arquivos" / "extra.txt"
        extra.write_bytes(b"e")
        self.rodar("1", "")
        self.assertTrue(extra.exists())
        self.rodar("1", "s")
        self.assertEqual(self.reunidos(), {"x.png": b"x"})

    def test_falha_na_copia_preserva_pasta_existente(self) -> None:
        self.criar_linha("a", {"x.png": b"x"})
        self.rodar("1")
        with mock.patch("artefatos.shutil.copy2", side_effect=OSError("disco cheio")):
            _, _, erros = self.rodar("1", "s")
        self.assertIn("disco cheio", erros)
        self.assertEqual(self.reunidos(), {"x.png": b"x"})

    def test_escolhe_planilha_e_repete_opcao_invalida(self) -> None:
        self.criar_linha("a", {"x.png": b"x"}, planilha="um")
        self.criar_linha("a", {"y.png": b"y"}, planilha="dois")
        self.assertEqual(self.rodar("9", "abc", "2", "1", "0")[0], 0)
        self.assertEqual(self.reunidos(planilha="um"), {"x.png": b"x"})
        self.assertFalse((self.destino / "dois").exists())

    def test_rejeita_saida_ausente_e_destino_interno(self) -> None:
        self.assertEqual(self.rodar()[0], 2)
        self.criar_linha("a", {"x.png": b"x"})
        self.destino = self.saida / "reunidos"
        self.assertEqual(self.rodar("1")[0], 2)
        self.assertFalse(self.destino.exists())


if __name__ == "__main__":
    unittest.main()
