"""
Coordinator module for managing crawling and downloading workflows.

This module handles the main coordination logic between crawler and downloader
workers, including queue management and response processing.
"""
import os
import queue
import logging
import threading
from typing import Set, Dict, Tuple, Any, Optional

from storage import Storage
from workers import CrawlRequest, CrawlResponse, DownloadRequest, DownloadResponse


# Maximum queue size for backpressure
MAX_QUEUE_SIZE = 50


# Provider configurations
PROVIDER_CONFIGS = {
    "unsplash": {
        "categories": [
            "https://unsplash.com",
            "https://unsplash.com/t/wallpapers",
            "https://unsplash.com/t/nature",
            "https://unsplash.com/t/technology",
        ],
    },
    "pexels": {
        "categories": [
            "https://www.pexels.com",
            "https://www.pexels.com/search/wallpaper/",
            "https://www.pexels.com/search/nature/",
            "https://www.pexels.com/search/technology/",
        ],
    },
}


def handle_responses(storage, logger, incoming, queued, widths, timeout: int = 30) -> bool:
    """
    Handle responses from crawler and downloader workers.
    
    Args:
        storage: Storage instance for persisting data
        logger: Logger instance
        incoming: Queue containing worker responses
        queued: Set of queued image IDs
        widths: Tuple of image widths to download
        timeout: Maximum time to wait for responses
        
    Returns:
        bool: True if not terminated, False if terminated
    """
    terminated = False
    considered = taken = downloaded = size = orphaned = 0
    
    try:
        while True:
            try:
                value = incoming.get(block=True, timeout=timeout)
            except queue.Empty:
                break
                
            if value is None:
                terminated = True
                break
            
            if isinstance(value, CrawlResponse):
                new_urls = {
                    a.id: a.follow
                    for a in value.data
                    if a.id and a.follow and not storage.is_visited(a.id)
                }
                
                for a in value.data:
                    if a.id and a.url and a.follow:
                        considered += 1
                        kwargs = {"follow": a.follow, "description": a.description, "tags": a.tags}
                        flags = "t" if a.tags else ""
                        
                        visited = storage.set_visited(
                            a.id, a.url, flags, kwargs,
                            lambda p, n: ({**p, **n, "tags": n.get("tags", p.get("tags"))}, flags)
                        )
                        taken += 1 if visited else 0
                    else:
                        orphaned += 1
                
                if new_urls:
                    storage.push_batch(new_urls)
            
            elif isinstance(value, DownloadResponse):
                queued.discard(value.id)
                if isinstance(value.data, bytes):
                    storage.set_downloaded(value.width, value.id, value.data)
                    downloaded += 1
                    size += len(value.data)
                    
    except queue.Empty:
        pass
    
    logger.debug(f"Processed: {taken}/{considered}/{orphaned} + {downloaded}/{size}")
    logger.debug(f"Visited: {storage.visited_count()}")
    for w in widths:
        left = storage.visited_count() - storage.downloaded_count(w)
        logger.debug(f"Downloaded: {storage.downloaded_count(w)} + {left}/{w}")
    
    return not terminated


def coordinate(incoming, crawl_requests, crawl_limit: int, crawl_workers: int, download_workers: int,
               download_requests, download_widths, download_batch_size: int,
               max_queue_size: int = MAX_QUEUE_SIZE, provider: str = "unsplash", 
               initial_urls: list = None):
    """
    Main coordination loop for managing crawl and download workflows.
    
    Args:
        incoming: Queue for worker responses
        crawl_requests: Queue for crawl requests
        crawl_limit: Maximum number of images to crawl
        download_workers: Number of download worker threads
        download_requests: Queue for download requests
        download_widths: Tuple of image widths to download
        download_batch_size: Number of images to queue per batch
        max_queue_size: Maximum queue size for backpressure
    """
    logger = logging.getLogger("coordinator")
    queued: Set[str] = set()
    
    script_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(script_dir)
    storage = Storage.open(os.path.join(project_root, provider), widths=download_widths)
    logger.info(f"Storage: {storage._root}")
    
    # Build category URLs based on user input or defaults
    # initial_urls should already be set by main.py, but provide fallback
    if not initial_urls:
        if provider == "unsplash":
            initial_urls = [
                "https://unsplash.com",
                "https://unsplash.com/t/wallpapers",
                "https://unsplash.com/t/nature",
                "https://unsplash.com/t/technology",
            ]
        else:  # pexels
            initial_urls = [
                "https://www.pexels.com",
                "https://www.pexels.com/search/wallpaper/",
                "https://www.pexels.com/search/nature/",
                "https://www.pexels.com/search/technology/",
            ]
    
    for url in initial_urls:
        crawl_requests.put(CrawlRequest(id=None, follow=url))
    
    logger.info(f"Added {len(initial_urls)} initial URLs to crawl for {provider}")
    
    # Wait for initial crawl
    handle_responses(storage, logger, incoming, queued, download_widths, timeout=60)
    
    # Main loop
    consecutive_empty = 0
    max_consecutive_empty = 3
    
    while True:
        total = 0
        
        # Queue downloads (with backpressure check)
        if download_workers:
            current_crawl_size = crawl_requests.qsize()
            current_download_size = download_requests.qsize()
            
            # Apply backpressure - reduce downloads if queues are full
            if current_crawl_size >= max_queue_size * 0.8:
                logger.warning(f"Backpressure: crawl queue ({current_crawl_size}) is filling up")
            else:
                for width in download_widths:
                    for img_id, url in storage.get_downloadable(download_batch_size, width, queued):
                        if img_id not in queued:
                            queued.add(img_id)
                            download_requests.put(DownloadRequest(id=img_id, url=url, width=width))
                            total += 1
                    
                    if total > 0:
                        logger.info(f"Queued {total} downloads for width {width}")
        
        # Queue more crawls (with backpressure control)
        should_queue_crawl = (
            crawl_limit > storage.visited_count() and
            crawl_requests.qsize() < max_queue_size * 0.5
        )
        
        if should_queue_crawl:
            batch = storage.pop_batch()
            if batch:
                consecutive_empty = 0
                for img_id, follow in batch.items():
                    crawl_requests.put(CrawlRequest(id=img_id, follow=follow))
                logger.info(f"Added {len(batch)} URLs to crawl")
            else:
                consecutive_empty += 1
                if consecutive_empty >= max_consecutive_empty:
                    logger.info("No more URLs to crawl after multiple attempts")
        
        # Process responses
        if not handle_responses(storage, logger, incoming, queued, download_widths, timeout=30):
            break
        
        # Check if done
        pending_crawl = crawl_requests.qsize()
        pending_download = download_requests.qsize()
        remaining = max(0, crawl_limit - storage.visited_count())
        
        # Check for termination conditions
        if pending_crawl == 0 and pending_download == 0 and remaining == 0:
            # All work complete - signal workers to stop
            logger.info(f"Completed: {storage.visited_count()} visited, {storage.downloaded_count(download_widths[0])} downloaded")
            
            # Send termination signals to all crawlers and downloaders
            for _ in range(download_workers):
                download_requests.put(None)
            for _ in range(crawl_workers):
                crawl_requests.put(None)
            logger.info("Coordination completed")
            break
        
        # Log progress periodically
        logger.info(f"Progress: {storage.visited_count()}/{crawl_limit} visited, "
                   f"{storage.downloaded_count(download_widths[0])} downloaded, "
                   f"pending: {pending_crawl} crawl, {pending_download} download")


def setup_graceful_shutdown():
    """Set up graceful shutdown handling."""
    def signal_handler(signum, frame):
        logger = logging.getLogger("coordinator")
        logger.info(f"Received signal {signum}, initiating graceful shutdown...")
        # The actual shutdown is handled in the main coordination loop
        # This just logs the signal
    
    import signal
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
