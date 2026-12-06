ARG PYTHON_IMAGE=python:3.13-slim
FROM ${PYTHON_IMAGE}
WORKDIR /app
COPY opsagent /app/opsagent
RUN useradd --create-home app && mkdir /app/data && chown app:app /app/data
USER app
EXPOSE 8000 8001
CMD ["python", "-m", "opsagent.server"]

