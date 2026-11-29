FROM python:3.14-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
# Which OpenAI model the agent reasons with. The team's choice.
ENV OPENAI_MODEL=gpt-5.4-mini
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# The deploy command adds the platform_agent library next to these files.
COPY . .
CMD ["python", "agent.py"]
