FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd --no-create-home --uid 10001 sync
USER sync
# Dry run by default; the deployed job passes --apply explicitly.
ENTRYPOINT ["python", "sync.py"]
