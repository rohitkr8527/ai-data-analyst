FROM python:3.12-slim
ENV OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1
RUN pip install --no-cache-dir pandas==2.2.3
WORKDIR /opt/analyst
COPY worker.py .
USER 65534:65534
ENTRYPOINT ["python", "-I", "/opt/analyst/worker.py"]
