"""Chat site. The page is in site.py. The JSON routes are in api.py."""

from fastapi import FastAPI, Request

from agent.config import prepare
from web import api, runtime, site

app = FastAPI()


@app.middleware("http")
async def _ready(request: Request, call_next):
    prepare()
    runtime.attach_logs()
    runtime.ensure_watch()
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    return response


site.mount(app)
app.include_router(site.router)
app.include_router(api.router)


def main():
    import uvicorn

    runtime.attach_logs()
    prepare()
    runtime.ensure_watch()
    uvicorn.run(app, host="127.0.0.1", port=5050)


if __name__ == "__main__":
    main()
