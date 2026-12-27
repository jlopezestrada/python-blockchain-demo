# The project has no dependencies, so the image is Python plus the source code.
FROM python:3.14-slim

WORKDIR /app
COPY main.py ./
COPY src ./src

RUN useradd --create-home learner && mkdir /data && chown learner /data
USER learner
ENV PYTHONUNBUFFERED=1
EXPOSE 8000

# Python as process 1 ignores the default stop signal. This is the same as Ctrl+C.
STOPSIGNAL SIGINT

ENTRYPOINT ["python", "main.py"]
CMD ["web", "--host", "0.0.0.0", "--no-browser"]
