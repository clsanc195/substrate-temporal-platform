FROM python:3.14-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# The deploy command adds the platform_sdk library next to these files.
COPY . .
RUN python -c "import worker"
CMD ["python", "worker.py"]
