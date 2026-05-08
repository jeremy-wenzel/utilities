#!/usr/bin/env python3
"""
Downloads the latest static website release from GitHub, validates its SHA-256 checksum,
deploys it to a target directory, and cleans up temporary files.

Usage:
    python deploy.py --deploy-path /path/to/deploy --api-url URL

Exit codes:
    0  - Success
    1  - Download or general failure
    2  - SHA-256 checksum mismatch
"""

import argparse
import hashlib
import logging
import os
import shutil
import sys
import tempfile
import urllib.request
from datetime import datetime
from pathlib import Path
from urllib.error import URLError
import json


def setup_logging(log_file: Path) -> logging.Logger:
    """Set up logging with file and console output."""
    logger = logging.getLogger("blog-deploy")
    logger.setLevel(logging.DEBUG)

    # Create formatters
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )

    # File handler
    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(formatter)
    logger.addHandler(fh)

    # Console handler
    ch = logging.StreamHandler()
    ch.setLevel(logging.DEBUG)
    ch.setFormatter(formatter)
    logger.addHandler(ch)

    return logger


def fetch_latest_release(api_url: str) -> dict:
    """Fetch the latest release metadata from GitHub API."""
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "blog-deploy-script"
    }

    req = urllib.request.Request(api_url, headers=headers)
    try:
        with urllib.request.urlopen(req) as response:
            return json.loads(response.read().decode("utf-8"))
    except URLError as e:
        raise RuntimeError(f"Failed to fetch latest release from GitHub API: {e}") from e


def download_file(url: str, destination: Path) -> None:
    """Download a file from URL to destination."""
    try:
        urllib.request.urlretrieve(url, destination)
    except URLError as e:
        raise RuntimeError(f"Failed to download {url}: {e}") from e


def calculate_sha256(file_path: Path) -> str:
    """Calculate SHA-256 hash of a file."""
    sha256_hash = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(4096), b""):
            sha256_hash.update(chunk)
    return sha256_hash.hexdigest().lower()


def validate_sha256_hash(hash_string: str) -> bool:
    """Validate that a string is a valid SHA-256 hex hash."""
    return len(hash_string) == 64 and all(c in "0123456789abcdef" for c in hash_string)


def extract_archive(zip_path: Path, destination: Path) -> None:
    """Extract a zip archive to the destination directory."""
    import zipfile

    try:
        with zipfile.ZipFile(zip_path, "r") as zip_ref:
            zip_ref.extractall(destination)
    except Exception as e:
        raise RuntimeError(f"Failed to extract archive to {destination}: {e}") from e


def main():
    # Parse command-line arguments
    parser = argparse.ArgumentParser(
        description="Deploy the latest static website release from GitHub"
    )
    parser.add_argument(
        "--deploy-path",
        required=True,
        help="The directory to deploy the static website contents into"
    )
    parser.add_argument(
        "--api-url",
        required=True,
        help="GitHub API URL for fetching releases"
    )

    args = parser.parse_args()
    deploy_path = Path(args.deploy_path)

    # Set up logging
    log_dir = Path(tempfile.gettempdir())
    log_file = log_dir / f"blog-deploy-{datetime.now().strftime('%Y%m%d')}.log"
    logger = setup_logging(log_file)

    # Create temporary directory
    temp_dir = Path(tempfile.mkdtemp(prefix="blog-deploy-"))

    api_url = args.api_url

    try:
        logger.info("=== Blog deployment started ===")
        logger.info(f"Log file  : {log_file}")
        logger.info(f"Deploy path: {deploy_path}")

        # Fetch latest release
        logger.info("Fetching latest release metadata from GitHub API...")
        release = fetch_latest_release(api_url)

        release_tag = release.get("tag_name")
        logger.info(f"Latest release tag: {release_tag}")

        # Version check
        version_file = deploy_path / "version.txt"
        if version_file.exists():
            deployed_version = version_file.read_text(encoding="utf-8").strip()
            logger.info(f"Currently deployed version: {deployed_version}")
            if deployed_version == release_tag:
                logger.info(f"Already on latest release ({release_tag}). Nothing to do.")
                return 0
            logger.info(f"Update available: '{deployed_version}' -> '{release_tag}'.")
        else:
            logger.info(f"No version.txt found at '{version_file}' — assuming first deployment.")

        # Find assets
        zip_asset = None
        sha_asset = None

        for asset in release.get("assets", []):
            if asset["name"] == "blog-dist.zip":
                zip_asset = asset
            elif asset["name"] == "blog-dist.zip.sha256":
                sha_asset = asset

        if not zip_asset:
            logger.error(f"Asset 'blog-dist.zip' not found in release '{release_tag}'.")
            return 1

        if not sha_asset:
            logger.error(f"Asset 'blog-dist.zip.sha256' not found in release '{release_tag}'.")
            return 1

        # Download assets
        logger.info(f"Temporary directory: {temp_dir}")

        zip_path = temp_dir / "blog-dist.zip"
        sha_path = temp_dir / "blog-dist.zip.sha256"

        logger.info(f"Downloading blog-dist.zip from {zip_asset['browser_download_url']}...")
        download_file(zip_asset["browser_download_url"], zip_path)
        zip_size_kb = zip_path.stat().st_size / 1024
        logger.info(f"blog-dist.zip downloaded ({zip_size_kb:.1f} KB).")

        logger.info(f"Downloading blog-dist.zip.sha256 from {sha_asset['browser_download_url']}...")
        download_file(sha_asset["browser_download_url"], sha_path)
        logger.info("blog-dist.zip.sha256 downloaded.")

        # Validate SHA-256
        logger.info("Validating SHA-256 checksum...")

        # The .sha256 file uses sha256sum format: "<hex>  <filename>"
        # Split on whitespace and take the first token to be safe with either format.
        sha_file_content = sha_path.read_text(encoding="utf-8").strip()
        expected_hash = sha_file_content.split()[0].lower()

        if not validate_sha256_hash(expected_hash):
            logger.error(f"The .sha256 file does not contain a valid SHA-256 hex string (got: '{expected_hash}').")
            return 2

        actual_hash = calculate_sha256(zip_path)

        logger.info(f"Expected : {expected_hash}")
        logger.info(f"Computed : {actual_hash}")

        if expected_hash != actual_hash:
            logger.error("SHA-256 checksum mismatch — the downloaded file may be corrupt or tampered with.")
            return 2

        logger.info("SHA-256 checksum verified successfully.")

        # Deploy
        logger.info(f"Deploying to '{deploy_path}'...")

        if not deploy_path.exists():
            logger.info("Deploy path does not exist; creating it.")
            try:
                deploy_path.mkdir(parents=True, exist_ok=True)
            except Exception as e:
                logger.error(f"Failed to create deploy directory '{deploy_path}': {e}")
                return 1

        try:
            extract_archive(zip_path, deploy_path)
        except Exception as e:
            logger.error(f"Failed to extract archive: {e}")
            return 1

        logger.info("Deployment complete.")

        # Cleanup
        logger.info("Removing temporary files...")
        try:
            shutil.rmtree(temp_dir)
            logger.info("Temporary files removed.")
        except Exception as e:
            logger.warning(f"Could not fully remove temporary directory '{temp_dir}': {e}")

        logger.info(f"=== Blog deployment finished successfully. Release: {release_tag} ===")
        return 0

    except Exception as e:
        logger.error(f"Deployment failed: {e}")
        try:
            shutil.rmtree(temp_dir)
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
