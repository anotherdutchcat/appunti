"""
Crea l'installer per Windows in un solo comando:

    python build_installer.py                 # build dell'eseguibile + installer
    python build_installer.py --skip-build    # riusa dist\\AppuntiAudio gia' pronto
    python build_installer.py --version 1.2.0 # numero di versione mostrato nell'installer

Prerequisiti:
  - pip install -r requirements.txt
  - Inno Setup 6.3+ installato (https://jrsoftware.org/isdl.php)

Risultato:  installer\\AppuntiAudio-Setup.exe
"""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

here = Path(__file__).resolve().parent

ap = argparse.ArgumentParser()
ap.add_argument("--skip-build", action="store_true", help="non rifare l'eseguibile")
ap.add_argument("--model", default="small", help="modello Whisper da includere (base, small, medium)")
ap.add_argument("--version", default="1.0.0")
args = ap.parse_args()


def find_iscc() -> str | None:
    found = shutil.which("ISCC") or shutil.which("ISCC.exe")
    if found:
        return found
    roots = [os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
             os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")]
    for root in filter(None, roots):
        cand = Path(root) / "Inno Setup 6" / "ISCC.exe"
        if cand.exists():
            return str(cand)
    return None


iscc = find_iscc()
if not iscc:
    sys.exit("Non trovo Inno Setup. Installalo da https://jrsoftware.org/isdl.php e rilancia questo script.")

if not args.skip_build:
    subprocess.check_call([sys.executable, "build.py", "--model", args.model], cwd=here)

dist = here / "dist" / "AppuntiAudio"
if not (dist / "AppuntiAudio.exe").exists():
    sys.exit(f"Non trovo {dist / 'AppuntiAudio.exe'}. Lancia prima 'python build.py' (senza --onefile).")

subprocess.check_call([iscc, f"/DMyAppVersion={args.version}", "installer.iss"], cwd=here)
print(f"\nFatto! L'installer e' qui:\n  {here / 'installer' / 'AppuntiAudio-Setup.exe'}")
