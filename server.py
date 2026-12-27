"""Local web demo and HTTP API. Run with python server.py."""
from contextlib import asynccontextmanager
import json
import logging
import os
from pathlib import Path
import threading
from time import perf_counter
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.sqlite import SqliteSaver
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from typing import Annotated
import uvicorn

from agent import build
from policy import Index, sample

WEB = Path(__file__).resolve().parent / "web"
LABELS = {"dispatch":"判断意图","route":"检查查询条件","retrieve":"匹配制度条款",
          "answer":"核对金额与出处","compare":"计算超额","plan_trip":"逐日核算与方案比较"}
log = logging.getLogger("uvicorn.error")


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]
    thread_id: UUID = Field(default_factory=uuid4)


def create_app(data=None, models=None):
    folder = Path(data or os.getenv("TRAVEL_DATA", ".local"))
    config = models if models is not None else {
        key:os.getenv("TRAVEL_"+key.upper()) for key in ("router","model","embed")
    }

    @asynccontextmanager
    async def lifespan(app):
        folder.mkdir(parents=True, exist_ok=True)
        with SqliteSaver.from_conn_string(str(folder/"sessions.sqlite")) as saver:
            index = Index(sample(),config.get("embed"),str(folder/"vectors.sqlite"))
            app.state.flow = build(index,saver,config.get("model"),config.get("router"))
            yield

    app = FastAPI(title="行程簿 · 差旅政策助手", lifespan=lifespan)
    locks = [threading.Lock() for _ in range(128)]

    @app.get("/")
    def home():
        return FileResponse(WEB/"index.html")

    @app.get("/api/health")
    def health():
        return {"status":"ok","sample":True, "configured":{k:bool(v) for k,v in config.items()}}

    def events(body):
        started = perf_counter()
        thread = str(body.thread_id)
        settings = {"configurable":{"thread_id":"web/"+thread}}
        # 同会话内串行处理，避免后一次请求读取上一次的中间状态。
        with locks[body.thread_id.int % len(locks)]:
            result = {}
            trace = []
            last = perf_counter()
            for chunk in app.state.flow.stream({"question":body.question}, settings, stream_mode="updates"):
                for name, change in chunk.items():
                    if name not in LABELS:
                        continue
                    result.update(change)
                    now = perf_counter()
                    step = {"node":name,"label":LABELS[name],"ms":round((now-last)*1000,1)}
                    last = now
                    trace.append(step)
                    yield "step", step
            elapsed = round((perf_counter()-started)*1000,1)
            log.info("workflow=%s routing=%s verified=%s duration_ms=%s",
                     result["workflow"],result["routing"],result["verified"],elapsed)
            yield "result", {**result,"thread_id":thread,"trace":trace,"ms":elapsed}

    @app.post("/api/chat")
    def chat(body: Question):
        for event, value in events(body):
            if event == "result":
                return value

    @app.post("/api/chat/stream")
    def stream(body: Question):
        def frames():
            yield "event: start\ndata: " + json.dumps({"thread_id":str(body.thread_id)}) + "\n\n"
            try:
                for event, data in events(body):
                    yield f"event: {event}\ndata: {json.dumps(data,ensure_ascii=False)}\n\n"
            except Exception:
                log.exception("Graph execution failed")
                yield 'event: error\ndata: {"message":"请求未完成，请重新查询。"}\n\n'
        return StreamingResponse(frames(), media_type="text/event-stream", headers={
            "Cache-Control":"no-cache","X-Accel-Buffering":"no"})

    app.mount("/web", StaticFiles(directory=WEB), name="web")
    return app


app = create_app()

if __name__ == "__main__":
    uvicorn.run(app,host="127.0.0.1",port=8770)
