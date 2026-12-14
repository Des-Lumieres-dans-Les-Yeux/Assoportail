# Même version que la CI (tests) et que pyproject.toml : toutes les dépendances
# y ont des wheels binaires, aucune compilation dans l'image.
FROM python:3.13-slim

WORKDIR /app

# Runtime system libraries only (no compiler: every Python dependency ships
# a binary wheel for this Python version)
RUN apt-get update && apt-get install -y --no-install-recommends \
    # WeasyPrint dependencies (PDF generation)
    libpango-1.0-0 \
    libpangocairo-1.0-0 \
    libgdk-pixbuf-2.0-0 \
    libcairo2 \
    fonts-dejavu-core \
    # LibreOffice headless (DOCX → PDF conversion for CERFA)
    libreoffice-writer-nogui \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY . .

# Create upload directory and make entrypoint executable
RUN mkdir -p /data/uploads && chmod +x /app/docker/entrypoint.sh

# Run as non-root user
RUN useradd -m -u 1000 appuser && chown -R appuser:appuser /app /data
USER appuser

EXPOSE 8000

CMD ["/app/docker/entrypoint.sh"]
