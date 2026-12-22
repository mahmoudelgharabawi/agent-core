"""Chat site. One conversation, saved history, timers from the same chat."""
from flask import Flask, jsonify, render_template, request

from agent.config.paths import prepare
from web import runtime

app = Flask(__name__, template_folder="templates", static_folder="static")


@app.before_request
def _ready():
    prepare()
    runtime.attach_logs()
    runtime.ensure_watch()


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/status")
def api_status():
    return jsonify(runtime.status())


@app.get("/api/logs")
def api_logs():
    return jsonify(runtime.logs())


@app.get("/api/skills")
def api_skills():
    return jsonify(runtime.list_skills())


@app.post("/api/skills")
def api_add_skill():
    body = request.get_json(silent=True) or {}
    skill, error = runtime.add_skill(
        body.get("name"), body.get("description"), body.get("body")
    )
    if error:
        return jsonify({"error": error}), 400
    return jsonify(skill)


@app.get("/api/chats")
def api_chats():
    return jsonify(runtime.chats())


@app.get("/api/chats/<chat_id>")
def api_chat(chat_id):
    row = runtime.chat(chat_id)
    if row is None:
        return jsonify({"error": "No such chat."}), 404
    return jsonify(row)


@app.delete("/api/chats/<chat_id>")
def api_delete_chat(chat_id):
    if not runtime.remove_chat(chat_id):
        return jsonify({"error": "No such chat."}), 404
    return jsonify({"ok": True})


@app.post("/api/messages")
def api_messages():
    body = request.get_json(silent=True) or {}
    job, error = runtime.start_chat(
        body.get("prompt"),
        body.get("chat_id") or None,
        body.get("model") or None,
    )
    if error:
        return jsonify({"error": error}), 400
    return jsonify(job)


@app.get("/api/turns/<job_id>")
def api_turn(job_id):
    job = runtime.chat_job(job_id)
    if job is None:
        return jsonify({"error": "No such turn."}), 404
    return jsonify(job)


@app.post("/api/telegram/start")
def api_telegram_start():
    message = runtime.start_telegram()
    code = 400 if message and not runtime.telegram_running() else 200
    return jsonify({"message": message, "status": runtime.status()}), code


def main():
    runtime.attach_logs()
    prepare()
    runtime.ensure_watch()
    app.run(host="127.0.0.1", port=5050, debug=False, threaded=True)


if __name__ == "__main__":
    main()
