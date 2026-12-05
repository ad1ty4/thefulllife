import logging
from dataclasses import dataclass

from fastapi import Request

log = logging.getLogger(__name__)


def current_user(request: Request):
    log.info("Headers %s", request.headers)


@dataclass(frozen=True)
class User:
    sub: str
