FROM python:3.14-slim
WORKDIR /app
COPY 资料库 /app/资料库
ENV LIBRARY_ALLOW_ANY_HOST=1
EXPOSE 8787
# python -m 资料库.server --host 0.0.0.0 --port 8787
ENTRYPOINT ["python", "-m", "资料库.server", "--host", "0.0.0.0", "--port", "8787"]
CMD ["--data", "/data"]
