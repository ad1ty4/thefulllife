#!/bin/sh
# Package the API for Lambda (Python 3.13, x86_64) without Docker:
#   backend/.build/              unpacked package
#   backend/dist/humsafar-api.zip  upload this as the Lambda function's code
set -eu
cd "$(dirname "$0")/.."
rm -rf .build dist && mkdir .build dist
uv pip install --quiet --python 3.13 --python-platform x86_64-manylinux2014 --only-binary :all: \
  --target .build -r requirements.txt
cp -R app run.sh .build/
find .build -name '__pycache__' -type d -prune -exec rm -rf {} +
chmod 755 .build/run.sh
(cd .build && zip -qr -X ../dist/humsafar-api.zip .)
echo "Built dist/humsafar-api.zip ($(du -h dist/humsafar-api.zip | cut -f1))"
