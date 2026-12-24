import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .api import chat, system
from .core import tracing

logging.basicConfig(
    level=logging.INFO, format="%(levelname)s:%(name)s:%(message)s%(trace)s"
)
for handler in logging.getLogger().handlers:
    handler.addFilter(tracing.TraceIdLogFilter())

tracing.setup()

# FastAPI's own request spans end after the response's last message, when Lambda may already
# have frozen the process; TraceMiddleware makes the request span instead.
app = FastAPI(title="Humsafar API", redoc_url=None, telemetry={"tracing": False})
app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://app.thefulllife.in", "http://localhost:5173"],
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
    max_age=600,
)
app.add_middleware(tracing.TraceMiddleware)  # added last, so it runs first

app.include_router(chat.router)
app.include_router(system.router)
