# Builds dist\SmashCat\SmashCat.exe (self-contained: Python, model, word data, sprites).
#   powershell -ExecutionPolicy Bypass -File build.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$py = ".\.venv\Scripts\python.exe"

& $py -m pip install --quiet pyinstaller
if (-not (Test-Path assets\cat_idle.png)) { & $py make_sprites.py }
if (-not (Test-Path data\lm_cache.pkl)) { & $py -c "from lm import LanguageModel; LanguageModel('data')" }
$model = & $py -c "from huggingface_hub import snapshot_download as s; print(s('HuggingFaceTB/SmolLM2-135M'))"

# ship clean defaults, not this machine's window position / tweaks
New-Item -ItemType Directory -Force build | Out-Null
& $py -c "import json; c=json.load(open('config.json',encoding='utf-8')); c['ui'].update(x=None,y=None); c.update(dry_run=False,debug=False); json.dump(c,open('build/config.json','w',encoding='utf-8'),indent=2)"

& $py -m PyInstaller --noconfirm --clean --windowed --name SmashCat `
    --icon assets\cat.ico `
    --add-data "assets\cat_*.png;assets" `
    --add-data "assets\cat.ico;assets" `
    --add-data "data\lm_cache.pkl;data" `
    --add-data "build\config.json;." `
    --add-data "user_words.txt;." `
    --add-data "$model;models\SmolLM2-135M" `
    --hidden-import pystray._win32 `
    --collect-submodules transformers.models.llama `
    --collect-submodules transformers.models.gpt2 `
    --recursive-copy-metadata transformers `
    --collect-data transformers `
    --collect-data kernels `
    --exclude-module matplotlib --exclude-module IPython --exclude-module pytest `
    cat_app.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
"Built: $PSScriptRoot\dist\SmashCat\SmashCat.exe"
