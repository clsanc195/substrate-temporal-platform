FROM python:3.14-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Generate the Substrate gRPC stubs (ateapi_pb2, ateapi_pb2_grpc) next to the app.
COPY proto proto
RUN python -m grpc_tools.protoc -I proto --python_out=. --grpc_python_out=. proto/ateapi.proto
COPY app app
# Fail the build, not the pod, on an import error.
RUN python -c "import app.main"
CMD ["python", "-m", "app.main"]
