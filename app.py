from pathlib import Path
import json
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from generate_signals import main as run_analysis

app = FastAPI()
DATA_FILE = Path("latest_signals.json")
HTML_FILE = Path("index.html")

@app.get("/", response_class=HTMLResponse)
def read_index():
    return HTML_FILE.read_text(encoding="utf-8")

@app.get("/api/signals")
def get_signals():
    if not DATA_FILE.exists():
        run_analysis()
    return JSONResponse(json.loads(DATA_FILE.read_text(encoding="utf-8")))

@app.post("/api/refresh")
def refresh_signals():
    run_analysis()
    return {"status": "ok"}