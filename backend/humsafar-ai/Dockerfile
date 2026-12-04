FROM public.ecr.aws/docker/library/python:3.13-slim

# Lambda Web Adapter: turns Lambda events into HTTP requests to your app
COPY --from=public.ecr.aws/awsguru/aws-lambda-adapter:0.9.1 /lambda-adapter /opt/extensions/lambda-adapter

ENV PORT=8080 \
    AWS_LWA_INVOKE_MODE=response_stream \
    PYTHONUNBUFFERED=1

WORKDIR /var/task

# Install locked dependencies (no dev deps)
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv
COPY pyproject.toml uv.lock ./
RUN uv export --frozen --no-dev --no-emit-project -o requirements.txt \
 && pip install --no-cache-dir -r requirements.txt

COPY src/app ./app

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
