#!/bin/bash
# Build script for Music Tools API deployment package
set -e

# Clean previous build. zip keeps the files of an old archive, for example .env.
rm -rf dist music-tools-api-dist.zip
mkdir dist

# Copy source code and essentials
cp -r app main.py pyproject.toml uv.lock .python-version dist/

# Copy config and docs if needed
# Do not add .env. It has the API keys.
cp .env.example dist/
[ -d scripts ] && cp -r scripts dist/
[ -d outputs ] && cp -r outputs dist/
[ -d uploads ] && cp -r uploads dist/
[ -d examples ] && cp -r examples dist/
[ -d docs ] && cp -r docs dist/

# Remove __pycache__ and .DS_Store
find dist/ -type d -name '__pycache__' -exec rm -rf {} +
find dist/ -name '*.pyc' -delete
find dist/ -name '.DS_Store' -delete

# Create zip file
cd dist
zip -r ../music-tools-api-dist.zip .
cd ..

echo "Build complete: music-tools-api-dist.zip created."
