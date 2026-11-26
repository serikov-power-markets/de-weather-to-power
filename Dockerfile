# The daily forecasting job. Data, models and the store live in the mounted /app/data.
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home forecaster

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

COPY scripts ./scripts
RUN mkdir -p data && chown -R forecaster:forecaster /app
USER forecaster

ENTRYPOINT ["wxpower", "--root", "/app"]
CMD ["daily", "--live"]
