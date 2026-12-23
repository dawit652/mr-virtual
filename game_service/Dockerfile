FROM python:3.14-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py schema.sql game_service/
RUN python -m compileall -q game_service && useradd --no-create-home game
USER game
EXPOSE 8770
CMD ["python", "-m", "game_service", "--host", "0.0.0.0"]
