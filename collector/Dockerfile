FROM python:3.13-alpine

RUN apk add --no-cache openssh-client openssh-keygen iw

WORKDIR /app
COPY collector.py .

VOLUME /keys
EXPOSE 9877

CMD ["python", "-u", "/app/collector.py"]
