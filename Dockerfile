# Pinned interpreter; runtime is standard-library only, test toolchain fully pinned.
FROM python:3.12.8-slim-bookworm@sha256:2199a62885a12290dc9c5be3ca0681d367576ab7bf037da120e564723292a2f0

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=0 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src

WORKDIR /app
COPY requirements-dev.lock pyproject.toml ./
RUN pip install --no-deps -r requirements-dev.lock

COPY src ./src
COPY tests ./tests
COPY data ./data

# Build gate: the image only builds if every invariant test passes.
RUN python -m pytest -q -p no:cacheprovider

CMD ["python", "-m", "bondpricer", "demo", "--out", "/app/out"]
