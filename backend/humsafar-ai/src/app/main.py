import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .api import chat, system

app = FastAPI(title="Humsafar API", redoc_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://app.thefulllife.in", "http://localhost:5173"],
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
    max_age=600,
)

app.include_router(chat.router)
app.include_router(system.router)

logging.basicConfig(level=logging.INFO)
