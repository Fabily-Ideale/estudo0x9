import sys
import time
import uuid
from pathlib import Path

registro = Path(sys.argv[1])
prompt = next(argumento[3:] for argumento in sys.argv if argumento.startswith("-p="))
dados = prompt.rsplit("Dados do item:\n", 1)[1]
identificador = dados.splitlines()[0].removeprefix("id: ")
registro.mkdir(exist_ok=True)
(registro / f"{identificador}.{uuid.uuid4().hex}").touch()
chamadas = len(list(registro.glob(f"{identificador}.*")))

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

if "acao: lento" in dados:
    time.sleep(30)
if "acao: demorado" in dados:
    time.sleep(1.5)
if "acao: falhar" in dados or ("acao: instavel" in dados and chamadas == 1):
    Path("parcial.bin").write_bytes(b"\x00")
    print("error: falha simulada", file=sys.stderr)
    sys.exit(1)
if "acao: cota" in dados:
    print("error: Individual quota reached. Resets in 3h58m1s.", file=sys.stderr)
    sys.exit(3)
if "acao: imagem_sem_cota" in dados:
    print('RESOURCE_EXHAUSTED (HTTP 429): "Your quota will reset after 2h15m25s."')
    sys.exit(0)
if "acao: limite_curto" in dados and chamadas == 1:
    print("error: RESOURCE_EXHAUSTED (code 429): quota will reset after 2s.", file=sys.stderr)
    sys.exit(1)
if "acao: vazio" in dados:
    sys.exit(0)
if "acao: aviso" in dados:
    print("permissão negada", file=sys.stderr)
if "acao: arquivo" in dados:
    Path("imagem.bin").write_bytes(b"\x89\x00\xff")
    sys.exit(0)
print(dados)
