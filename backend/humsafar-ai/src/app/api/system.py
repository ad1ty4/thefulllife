import logging

from fastapi import APIRouter, Request, Response

router = APIRouter(prefix="/api")

log = logging.getLogger(__name__)


@router.get("/health")
def health():
    return Response(status_code=200, content="OK")


@router.get("/debug/headers")
def debug_headers(request: Request):
    log.info("Debug headers: %s", dict(request.headers))
    return Response(status_code=200, content="OK")
