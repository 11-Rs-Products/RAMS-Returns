# Build from the project folder: docker build -f website/Dockerfile -t rams .
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt requirements-website.txt ./
RUN pip install --no-cache-dir -r requirements-website.txt
COPY app.py ./
COPY rams ./rams
COPY website ./website
COPY .streamlit/config.toml ./.streamlit/config.toml
RUN useradd --create-home rams && mkdir /data && chown rams /data
USER rams
ENV RAMS_DATA_DIR=/data PYTHONUNBUFFERED=1
# Attach lasting storage at /data, or every student's work is lost when the server restarts.
VOLUME /data
EXPOSE 8501
CMD ["python", "website/start.py"]
