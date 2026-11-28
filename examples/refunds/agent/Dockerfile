FROM python:3.14-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
# The deploy command adds the platform_agent library next to these files.
COPY . .
CMD ["python", "agent.py"]
