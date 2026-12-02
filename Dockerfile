FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Dry run by default; the deployed job passes --apply explicitly.
ENTRYPOINT ["python", "sync.py"]
