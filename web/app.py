"""Chat site. One conversation, saved history, timers from the same chat."""

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from agent.config.paths import prepare
from web import runtime

WEB_DIR = Path(__file__).resolve().parent

app = FastAPI()
app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")
templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))
templates.env.auto_reload = True


@app.middleware("http")
async def _ready(request: Request, call_next):
    prepare()
    runtime.attach_logs()
    runtime.ensure_watch()
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    return response


async def _json_body(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse(request, "index.html")


@app.get("/api/status")
def api_status():
    return runtime.status()


@app.get("/api/logs")
def api_logs():
    return runtime.logs()


@app.get("/api/skills")
def api_skills():
    return runtime.list_skills()


@app.post("/api/skills")
async def api_add_skill(request: Request):
    body = await _json_body(request)
    skill, error = runtime.add_skill(
        body.get("name"), body.get("description"), body.get("body")
    )
    if error:
        return JSONResponse({"error": error}, status_code=400)
    return skill


@app.get("/api/chats")
def api_chats():
    return runtime.chats()


@app.get("/api/chats/{chat_id}")
def api_chat(chat_id: str):
    row = runtime.chat(chat_id)
    if row is None:
        return JSONResponse({"error": "No such chat."}, status_code=404)
    return row


@app.delete("/api/chats/{chat_id}")
def api_delete_chat(chat_id: str):
    if not runtime.remove_chat(chat_id):
        return JSONResponse({"error": "No such chat."}, status_code=404)
    return {"ok": True}


@app.post("/api/messages")
async def api_messages(request: Request):
    body = await _json_body(request)
    job, error = runtime.start_chat(
        body.get("prompt"),
        body.get("chat_id") or None,
        body.get("model") or None,
    )
    if error:
        return JSONResponse({"error": error}, status_code=400)
    return job


@app.get("/api/turns/{job_id}")
def api_turn(job_id: str):
    job = runtime.chat_job(job_id)
    if job is None:
        return JSONResponse({"error": "No such turn."}, status_code=404)
    return job


@app.post("/api/telegram/start")
def api_telegram_start():
    message = runtime.start_telegram()
    code = 400 if message and not runtime.telegram_running() else 200
    return JSONResponse(
        {"message": message, "status": runtime.status()}, status_code=code
    )


def main():
    import uvicorn

    runtime.attach_logs()
    prepare()
    runtime.ensure_watch()
    uvicorn.run(app, host="127.0.0.1", port=5050)


if __name__ == "__main__":
    main()
