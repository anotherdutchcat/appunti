"""
Crea l'eseguibile con PyInstaller.

    pip install -r requirements.txt
    python build.py                 # modello Whisper 'small' incluso
    python build.py --model base    # modello piu' leggero
    python build.py --onefile       # singolo .exe (avvio piu' lento)

Risultato: dist/AppuntiAudio/AppuntiAudio(.exe), con la cartella 'models' accanto.
Per gli appunti offline, metti un file .gguf in  models/llm/  (o sceglilo da Impostazioni).
"""

import argparse
import importlib.util
import subprocess
import sys
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--model", default="small")
ap.add_argument("--onefile", action="store_true")
args = ap.parse_args()

here = Path(__file__).resolve().parent

packages = ["faster_whisper", "ctranslate2", "onnxruntime", "av", "tokenizers",
            "soundcard", "anthropic", "huggingface_hub"]
if importlib.util.find_spec("llama_cpp"):
    packages.append("llama_cpp")
else:
    print("[nota] llama-cpp-python non installato: l'eseguibile usera' solo Claude per gli appunti.")

cmd = [
    sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
    "--name", "AppuntiAudio",
    "--onefile" if args.onefile else "--onedir",
    "--windowed",
]
for pkg in packages:
    cmd += ["--collect-all", pkg]
cmd += ["--hidden-import", "cffi", str(here / "appunti_gui.py")]

subprocess.check_call(cmd, cwd=here)

# Scarica il modello Whisper e mettilo accanto all'eseguibile
dist = here / "dist" if args.onefile else here / "dist" / "AppuntiAudio"
whisper_dir = dist / "models" / args.model
whisper_dir.mkdir(parents=True, exist_ok=True)
(dist / "models" / "llm").mkdir(parents=True, exist_ok=True)

from faster_whisper import download_model  # noqa: E402

download_model(args.model, output_dir=str(whisper_dir))

print(f"\nPronto: {dist}")
print(f"Per usare il modello locale copia un file .gguf in: {dist / 'models' / 'llm'}")
if args.onefile:
    print("Con --onefile la cartella 'models' deve restare accanto all'.exe.")
