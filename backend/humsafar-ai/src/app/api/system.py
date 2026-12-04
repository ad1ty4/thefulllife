from fastapi import APIRouter, Request, Response

router = APIRouter()


@router.get("/health")
def health():
    return Response(status_code=200, content="OK")


@router.get("/debug/headers")
def debug_headers(request: Request):
    return dict(request.headers)
