# Iterador de planilha para o Antigravity CLI

Executa `agy -p` uma vez para cada linha de uma planilha, sempre com o mesmo contexto global. Serve para qualquer tarefa que o Antigravity CLI consiga fazer: textos, classificação, imagens, código ou outros arquivos.

## Requisitos

- Python 3.11 ou mais recente
- [Antigravity CLI](https://antigravity.google/docs/cli/headless) instalado e autenticado (execute `agy` uma vez)
- Somente para `.xlsx`: `pip install openpyxl`

## Uso

1. Copie `contexto.exemplo.md` para `contexto.md` e descreva o objetivo, as regras e o formato esperado.
2. Confira os prompts sem gastar cota:

   ```
   python iterar.py exemplos/planilha.csv --simular
   ```

3. Teste com poucas linhas e depois execute o restante:

   ```
   python iterar.py exemplos/planilha.csv --limite 1
   python iterar.py exemplos/planilha.csv
   ```

## Planilha

- Formatos: `.csv` e `.tsv` (separados por vírgula, ponto e vírgula ou tabulação) e `.xlsx` (primeira aba).
- A primeira linha contém os nomes das colunas. Os nomes são livres: cada linha é enviada como `coluna: valor`, sem as células vazias.
- A coluna opcional `id` dá nome à pasta de resultado. Sem ela, ou com a célula vazia, é usado o número da linha, e inserir linhas no meio da planilha faz as seguintes serem executadas de novo.
- Em `.xlsx`, é lido o último valor calculado das fórmulas; abra e salve o arquivo antes se ele foi gerado por um programa.
- A planilha original nunca é alterada.

## Contexto global

O `contexto.md` é inserido no início de todos os prompts. Ele é ignorado pelo git porque muda de pessoa para pessoa. Para manter vários, crie arquivos como `contexto_resumos.md` e use `--contexto contexto_resumos.md`.

### Campos da planilha no contexto

Os dados da linha são sempre acrescentados ao fim do prompt. Para usar um valor em um ponto específico do contexto, escreva o nome da coluna entre chaves duplas:

| Campo | Resultado para a célula `Câmeras de segurança` |
|---|---|
| `{{nome}}` | `Câmeras de segurança` |
| `{{nome:arquivo}}` | `cameras_de_seguranca` |

O formato `:arquivo` serve para definir nomes de arquivos, por exemplo: "salve a imagem como `{{nome:arquivo}}.png`". Se a célula estiver vazia, ele usa o nome da pasta da linha.

Um campo que não corresponda a nenhuma coluna gera erro antes da primeira chamada. Para manter chaves duplas como texto, use uma barra invertida: `\{{texto}}`.

Não coloque senhas nem chaves no contexto: todo o conteúdo é enviado ao modelo.

## Resultados

```
saida/<planilha>/
  controle.csv          histórico de execuções, uma linha por resultado
  linhas/<id>/
    resposta.txt        texto devolvido pelo agy
    avisos.txt          diagnóstico, quando houver
    assinatura.txt      marca a linha como concluída
    arquivos/           pasta onde o agy executa; os arquivos criados nela ficam aqui
  anteriores/           resultados substituídos por uma nova execução
```

Repetir o mesmo comando continua de onde parou. São executadas novamente as linhas com erro e aquelas em que os dados, o contexto, o modelo ou os argumentos extras mudaram. Para refazer uma linha concluída, apague a pasta dela em `linhas/`.

A situação `concluida_com_aviso` indica que o `agy` terminou, mas emitiu algum diagnóstico, como uma ferramenta negada por falta de permissão. Essas linhas não são refeitas automaticamente; confira o `avisos.txt`.

## Tarefas que geram arquivos

Por padrão, uma linha é concluída quando o `agy` termina com sucesso e devolve texto ou arquivo. Se a tarefa precisa criar um arquivo, informe o padrão do nome:

```
python iterar.py planilha.csv --exigir-arquivo "*.png"
```

A linha sem arquivo nesse padrão é registrada como erro, passa por novas tentativas e continua pendente. Isso inclui linhas concluídas antes sem a opção. É verificada a existência de um arquivo não vazio, não a qualidade do conteúdo.

## Reunir os artefatos

Depois de executar a planilha, abra o menu interativo:

```
python artefatos.py
```

1. **Juntar todos os arquivos gerados em uma pasta:** copia o conteúdo de todas as pastas `arquivos/`. Se dois arquivos tiverem o mesmo nome, ambos recebem o `id` da linha no início.
2. **Juntar todas as respostas de texto:** cria um arquivo único e uma cópia por linha.

```
reunidos/<planilha>/
  arquivos/                     todos os arquivos gerados
  textos/
    todas_as_respostas.txt      respostas em sequência, identificadas pela linha
    por_linha/<id>.txt          uma resposta por arquivo
```

Os originais em `saida/` não são alterados. Entram somente as linhas concluídas, e o menu avisa quais ficaram sem arquivos ou sem texto. Se a pasta de destino já existir, ela é refeita do zero após confirmação. Use `--saida` e `--destino` para outras pastas.

## Opções

| Opção | Padrão | Função |
|---|---|---|
| `--contexto` | `contexto.md` | arquivo de contexto global |
| `--saida` | `saida` | pasta de resultados |
| `--modelo` | o do `agy` | modelo usado (`agy models` lista os disponíveis) |
| `--paralelo` | 3 | chamadas simultâneas |
| `--tempo-limite` | 300 | segundos por chamada |
| `--tentativas` | 3 | tentativas por linha, com espera crescente |
| `--max-falhas` | 5 | linhas com erro em sequência até parar; 0 desativa |
| `--exigir-arquivo` | | padrão de arquivo que cada linha precisa criar |
| `--limite` | todas | máximo de linhas pendentes nesta execução |
| `--simular` | | mostra os prompts sem chamar o `agy` |

Argumentos depois de `--` são repassados ao `agy`:

```
python iterar.py exemplos/planilha.csv -- --effort low
```

## Paralelismo e cota

Medição com 6 chamadas curtas, `agy` 1.5.32, em um computador com 4 CPUs lógicas:

| Simultâneas | Tempo total | Média por chamada |
|---|---|---|
| 1 | 32,1 s | 5,4 s |
| 3 | 11,8 s | 5,7 s |
| 6 | 9,6 s | 7,1 s |

Quando o `agy` informa que a cota acabou, o programa para de iniciar linhas, aguarda as chamadas ativas e mostra a previsão de renovação. Limites que se renovam em menos de um minuto passam pelas novas tentativas normais. Em tarefas de imagem, a falta de cota pode aparecer apenas no texto da resposta; use `--exigir-arquivo` para que ela seja reconhecida.

O paralelismo reduz o tempo, não o consumo. Mesmo um prompt mínimo usou cerca de 10 mil tokens de entrada por chamada. Consulte a cota com `agy usage` e use `--paralelo 1` se houver erros de limite de taxa.

## Segurança

- O programa não usa `--dangerously-skip-permissions`. Com planilhas de terceiros, não repasse essa opção: uma célula pode conter instruções maliciosas.
- O `agy` também lê arquivos de instruções, como `AGENTS.md`, do repositório em que executa. Para isolar a execução, use `--saida` com uma pasta fora deste repositório.
- O conteúdo da planilha e do contexto é enviado ao provedor do modelo.

## Autenticação e termos

O programa executa o `agy` sem modificações e não lê credenciais. Para usar uma chave de API em vez do login, siga a [documentação oficial](https://antigravity.google/docs/gemini-api). Antes de automatizar, leia a [FAQ](https://antigravity.google/docs/faq) e os [termos](https://antigravity.google/terms) do serviço. Este projeto não é oficial nem afiliado ao Antigravity.

## Limitações

- O contexto somado a uma linha precisa caber em um argumento de linha de comando: cerca de 32 mil caracteres no Windows e 128 KiB no Linux. O programa verifica isso antes de começar.
- Planilhas com o mesmo nome compartilham a pasta de resultados. Use `--saida` diferentes para separá-las.
- Não execute duas instâncias ao mesmo tempo para a mesma planilha e pasta de saída.

## Testes

```
python -m unittest discover -s testes
```

Os testes usam um `agy` simulado e não consomem cota.

## Licença

[CC0 1.0 Universal](LICENSE): domínio público, sem restrições de uso.
