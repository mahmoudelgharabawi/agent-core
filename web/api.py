"""JSON routes the browser calls."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from web import runtime

router = APIRouter(prefix="/api")


async def _json_body(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


@router.get("/status")
def api_status():
    return runtime.status()


@router.get("/logs")
def api_logs():
    return runtime.logs()


@router.get("/skills")
def api_skills():
    return runtime.list_skills()


@router.post("/skills")
async def api_add_skill(request: Request):
    body = await _json_body(request)
    skill, error = runtime.add_skill(
        body.get("name"), body.get("description"), body.get("body")
    )
    if error:
        return JSONResponse({"error": error}, status_code=400)
    return skill


@router.get("/chats")
def api_chats():
    return runtime.chats()


@router.get("/chats/{chat_id}")
def api_chat(chat_id: str):
    row = runtime.chat(chat_id)
    if row is None:
        return JSONResponse({"error": "No such chat."}, status_code=404)
    return row


@router.delete("/chats/{chat_id}")
def api_delete_chat(chat_id: str):
    if not runtime.remove_chat(chat_id):
        return JSONResponse({"error": "No such chat."}, status_code=404)
    return {"ok": True}


@router.post("/messages")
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


@router.get("/turns/{job_id}")
def api_turn(job_id: str):
    job = runtime.chat_job(job_id)
    if job is None:
        return JSONResponse({"error": "No such turn."}, status_code=404)
    return job


@router.post("/telegram/start")
def api_telegram_start():
    message = runtime.start_telegram()
    code = 400 if message and not runtime.telegram_running() else 200
    return JSONResponse(
        {"message": message, "status": runtime.status()}, status_code=code
    )
