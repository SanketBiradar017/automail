# One-time:  python -m venv .venv ; .\.venv\Scripts\python -m pip install -r requirements.txt
# Then:      .\run.ps1     ->  http://localhost:8000  (frontend is served by the backend; no second server)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
& .\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
