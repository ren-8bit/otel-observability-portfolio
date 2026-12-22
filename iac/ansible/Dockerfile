FROM python:3.15.3-slim

RUN pip install pip --upgrade
RUN pip install ansible

RUN apt-get update -y && \
      DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends

WORKDIR /work
