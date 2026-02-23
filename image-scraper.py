#!/usr/bin/env python
"""
Image Scraper - Main CLI Entry Point

A multi-threaded web scraper for downloading images from various providers.
"""
import os
import sys
import queue
import click
import logging
import threading
import signal

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "src"))

from workers import crawling, downloading
from coordinator import coordinate


def setup_logging(log_file: str = "scraper.log", quiet: bool = False, provider: str = "unsplash"):
    """
    Configure logging for the scraper.
    
    Args:
        log_file: Path to the log file
        quiet: If True, reduce logging verbosity
        provider: The image provider name
    """
    os.makedirs(provider, exist_ok=True)
    
    log_format = "%(asctime)s - %(levelname)s - %(message)s"
    formatter = logging.Formatter(log_format)
    
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO if not quiet else logging.WARNING)
    root_logger.handlers.clear()
    
    file_handler = logging.FileHandler(log_file)
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)
    
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    root_logger.addHandler(console_handler)
    
    return logging.getLogger("main")


# Global flag for graceful shutdown
_shutdown_event = threading.Event()


def signal_handler(signum, frame):
    """Handle shutdown signals gracefully."""
    logging.getLogger("main").info("Received shutdown signal, stopping...")
    _shutdown_event.set()


# Provider configurations
PROVIDER_CONFIGS = {
    "unsplash": {
        "name": "Unsplash",
        "base_url": "https://unsplash.com",
        "categories": [
            "https://unsplash.com",
            "https://unsplash.com/t/wallpapers",
            "https://unsplash.com/t/nature",
            "https://unsplash.com/t/technology",
        ],
    },
    "pexels": {
        "name": "Pexels",
        "base_url": "https://www.pexels.com",
        "categories": [
            "https://www.pexels.com",
            "https://www.pexels.com/search/wallpaper/",
            "https://www.pexels.com/search/nature/",
            "https://www.pexels.com/search/technology/",
        ],
    },
}


@click.command()
@click.option("--crawlers", default=2, type=int, help="Number of browser crawlers")
@click.option("--downloaders", default=2, type=int, help="Number of download workers")
@click.option("--width", default=0, type=int, help="Image width to download (0 for original size)")
@click.option("--crawl-limit", default=5, type=int, help="Max images to crawl")
@click.option("--provider", default="unsplash", type=click.Choice(["unsplash", "pexels"]), help="Image provider to scrape")
@click.option("--categories", default="", type=str, help="Comma-separated categories (unsplash: wallpapers,nature,technology | pexels: wallpaper,nature,technology)")
@click.option("--headless", default=False, type=bool, help="Run browser in headless mode (default: False)")
@click.option("--user-agent", default=None, type=str, help="Custom User-Agent string")
@click.option("--retries", default=3, type=int, help="Number of retry attempts for failed downloads")
@click.option("--timeout", default=30, type=int, help="Request timeout in seconds")
@click.option("--quiet", is_flag=True, help="Reduce logging verbosity")
def main(crawlers: int, downloaders: int, width: int, crawl_limit: int, provider: str, categories: str,
         headless: bool, user_agent: str, retries: int, timeout: int, quiet: bool):
    """
    Image Scraper - Main entry point.
    
    Downloads images from various providers using multi-threaded crawling and downloading.
    
    Args:
        width: Image width to download (or 'full' for original size)
    """
    # Handle width - 0 means full/original size
    if isinstance(width, str):
        try:
            download_width = int(width)
        except ValueError:
            download_width = 0  # Default to full size for any non-integer string
    else:
        download_width = width if width > 0 else 0
    
    logger = setup_logging(quiet=quiet, provider=provider)
    
    # Get provider configuration
    provider_config = PROVIDER_CONFIGS.get(provider, PROVIDER_CONFIGS["unsplash"])
    
    # Build category URLs based on user input or defaults
    if categories:
        # User specified categories
        cat_list = [c.strip() for c in categories.split(",")]
        initial_urls = []
        base = provider_config["base_url"]
        for cat in cat_list:
            if provider == "unsplash":
                initial_urls.append(f"{base}/t/{cat}")
            else:  # pexels
                initial_urls.append(f"{base}/search/{cat}/")
    else:
        # Use default categories
        initial_urls = provider_config["categories"]
    
    # Pass categories to coordinator
    logger.info(f"Categories: {initial_urls}")
    
    # Register signal handlers for graceful shutdown
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    
    # Display width nicely in logs
    display_width = "full" if download_width == 0 else download_width
    
    logger.info(f"Starting scraper: provider={provider}, crawlers={crawlers}, downloaders={downloaders}, width={display_width}, limit={crawl_limit}")
    logger.info(f"Options: headless={headless}, user_agent={user_agent}, retries={retries}, timeout={timeout}")
    
    # Create queues with configuration
    incoming = queue.Queue()
    crawl_requests = queue.Queue(maxsize=30)
    download_requests = queue.Queue()
    
    # Prepare worker configuration
    worker_config = {
        "headless": headless,
        "user_agent": user_agent,
        "retries": retries,
        "timeout": timeout,
        "provider": provider,
    }
    
    threads = []
    
    # Start crawler threads
    for i in range(crawlers):
        t = threading.Thread(target=crawling, args=(crawl_requests, incoming, i), daemon=True, kwargs=worker_config)
        t.start()
        threads.append(t)
        logger.info(f"Started crawler {i}")
    
    # Start downloader threads
    for i in range(downloaders):
        t = threading.Thread(target=downloading, args=(download_requests, incoming), daemon=True, kwargs=worker_config)
        t.start()
        threads.append(t)
        logger.info(f"Started downloader {i}")
    
    # Start coordinator thread
    coord_thread = threading.Thread(
        target=coordinate,
        args=(incoming, crawl_requests, crawl_limit, crawlers, downloaders, download_requests, (download_width,), 50),
        kwargs={"max_queue_size": 50, "provider": provider, "initial_urls": initial_urls},
        daemon=True
    )
    coord_thread.start()
    
    try:
        # Wait for coordinator to finish or interrupt
        while coord_thread.is_alive():
            coord_thread.join(timeout=1)
            if _shutdown_event.is_set():
                logger.info("Shutdown event received, stopping...")
                break
    except KeyboardInterrupt:
        logger.info("Interrupted by user")
    
    logger.info("Done.")


if __name__ == "__main__":
    main()
