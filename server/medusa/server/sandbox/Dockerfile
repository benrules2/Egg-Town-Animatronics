# The image deep thinking runs its Python in (see sandbox.py). Built on first
# start; rebuild with: docker build -t medusa-sandbox:1 server/sandbox
FROM python:3.12-slim
# An English word list at /usr/share/dict/words, for word puzzles.
RUN apt-get update && apt-get install -y --no-install-recommends wamerican \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir sympy==1.13.3 numpy==2.1.3
USER 65534:65534
WORKDIR /tmp
