FROM python:3.14-slim
# Substrate templates accept only literal env values, so defaults live here.
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
# An agent with dependencies would add:
#   COPY requirements.txt .
#   RUN pip install --no-cache-dir -r requirements.txt
COPY agent.py .
# The command is also set in the actor template; kept here so the image runs on its own.
CMD ["python", "/app/agent.py"]
