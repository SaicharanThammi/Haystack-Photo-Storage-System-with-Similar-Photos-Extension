FROM python:3.11-slim

WORKDIR /app

COPY services/discovery/requirements.txt requirements_discovery.txt
RUN pip install --no-cache-dir -r requirements_discovery.txt

RUN mkdir -p data

COPY services services/

CMD ["uvicorn", "services.discovery.main:app", "--host", "0.0.0.0", "--port", "8501"]