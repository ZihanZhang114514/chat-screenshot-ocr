# Install RapidOCR into a local folder (does not touch the global Python env).
# The tsinghua mirror in some environments does not carry rapidocr-onnxruntime,
# so this script forces the official PyPI index.
param(
    [string]$Target = "$(Split-Path -Parent $PSScriptRoot)\.libs",
    [string]$Python = "python"
)
$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force -Path $Target | Out-Null
& $Python -m pip install --disable-pip-version-check --no-warn-script-location `
    --target $Target -i https://pypi.org/simple rapidocr-onnxruntime
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
Write-Host "RapidOCR installed to $Target"
Write-Host "Now run, for example:"
Write-Host "  python scripts\chat_pipeline.py --img-dir D:\shots --out-dir D:\shots --contact 张子奥 --alias 'AAA电控张师傅=我' --libs '$Target'"
