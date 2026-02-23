"""
Worker modules for crawling and downloading images from Unsplash.

This module contains the crawler and downloader worker implementations
that run in separate threads.
"""
import time
import queue
import logging
import requests
from typing import Optional, Dict, Any

from typing import List, Optional
from dataclasses import dataclass

from unsplash import extract_visible_images, ImageAttribution
from pexels import extract_visible_images as pexels_extract, get_photo_download_url

from selenium.webdriver import Chrome
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.wait import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.by import By


# Default User-Agent string
DEFAULT_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

# Global session for connection pooling
_session: Optional[requests.Session] = None


def get_session() -> requests.Session:
    """
    Get or create a shared requests session for connection pooling.
    
    Returns:
        requests.Session: A shared session instance
    """
    global _session
    if _session is None:
        _session = requests.Session()
        # Configure connection pooling
        adapter = requests.adapters.HTTPAdapter(
            pool_connections=10,
            pool_maxsize=20,
            max_retries=0  # We handle retries manually
        )
        _session.mount('http://', adapter)
        _session.mount('https://', adapter)
    return _session


@dataclass
class DownloadRequest:
    """Request to download an image."""
    id: str
    url: str
    width: int


@dataclass
class DownloadResponse:
    """Response from a download operation."""
    id: str
    width: int
    data: Optional[bytes]


def downloading(incoming: queue.Queue, outgoing: queue.Queue,
                headless: bool = True, user_agent: Optional[str] = None,
                retries: int = 3, timeout: int = 30, provider: str = "unsplash"):
    """
    Download worker that fetches images from URLs.
    
    Args:
        incoming: Queue receiving DownloadRequest objects
        outgoing: Queue for sending DownloadResponse objects
        headless: (unused, kept for interface compatibility)
        user_agent: Custom User-Agent string
        retries: Number of retry attempts on failure
        timeout: Request timeout in seconds
        provider: Image provider (unsplash or pexels)
    """
    logger = logging.getLogger("downloading")
    
    # Set referer based on provider
    if provider == "pexels":
        referer = "https://www.pexels.com/"
    else:
        referer = "https://unsplash.com/"
    
    # Use provided user agent or default
    ua = user_agent or DEFAULT_USER_AGENT
    session = get_session()
    downloaded_count = 0
    failed_count = 0
    
    while True:
        value = incoming.get()
        if value is None:
            logger.info(f"Downloader finished: {downloaded_count} downloaded, {failed_count} failed")
            break
        
        data = None
        last_error = None
        
        for attempt in range(retries):
            try:
                headers = {
                    "User-Agent": ua,
                    "Accept": "image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.9",
                    "Referer": referer,
                }
                
                response = session.get(value.url, headers=headers, timeout=timeout)
                response.raise_for_status()
                
                # Validate content type
                content_type = response.headers.get("Content-Type", "")
                if "image" not in content_type:
                    logger.warning(f"Non-image content type: {content_type} for {value.id}")
                
                data = response.content
                break
                
            except requests.exceptions.Timeout:
                last_error = f"Timeout (attempt {attempt + 1}/{retries})"
                logger.warning(f"Download timeout: {value.id} - {last_error}")
            except requests.exceptions.HTTPError as e:
                last_error = f"HTTP error: {e} (attempt {attempt + 1}/{retries})"
                logger.warning(f"Download failed: {value.id} - {last_error}")
            except requests.exceptions.RequestException as e:
                last_error = f"Request error: {e} (attempt {attempt + 1}/{retries})"
                logger.warning(f"Download failed: {value.id} - {last_error}")
            
            if attempt < retries - 1:
                # Exponential backoff
                wait_time = 2 ** attempt
                time.sleep(wait_time)
        
        if data is None:
            logger.error(f"Download failed after {retries} attempts: {value.id} - {last_error}")
            failed_count += 1
        else:
            downloaded_count += 1
        
        outgoing.put(DownloadResponse(id=value.id, width=value.width, data=data))


@dataclass
class CrawlRequest:
    """Request to crawl a URL for images."""
    id: Optional[str]
    follow: str


@dataclass
class CrawlResponse:
    """Response from a crawl operation."""
    url: str
    data: List[ImageAttribution]


def wait_for_network_idle(driver, idle_threshold: float = 2, timeout: int = 30) -> bool:
    """
    Wait for network activity to be idle.
    
    Args:
        driver: Selenium WebDriver instance
        idle_threshold: Seconds of inactivity to consider idle
        timeout: Maximum wait time in seconds
        
    Returns:
        bool: True if idle state was reached, False if timeout
    """
    def get_idle_seconds() -> str:
        return """
            const now = performance.now();
            const latest = window.performance.getEntries()
                .filter(x => x.responseEnd)
                .reduce((latest, e) => Math.max(latest, e.responseEnd), 0);
            return (now - latest) / 1000;
        """
    
    def predicate(driver):
        return driver.execute_script(get_idle_seconds()) >= idle_threshold
    
    try:
        WebDriverWait(driver, timeout).until(predicate)
        return True
    except:
        return False


def create_driver(headless: bool = True, user_agent: Optional[str] = None) -> Chrome:
    """
    Create and configure a Selenium Chrome WebDriver.
    
    Args:
        headless: Run browser in headless mode
        user_agent: Custom User-Agent string
        
    Returns:
        Chrome: Configured WebDriver instance
    """
    options = Options()
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--disable-extensions")
    options.add_argument("--disable-gpu")
    options.add_argument("--window-size=1920,1080")
    
    if headless:
        options.add_argument("--headless=new")
    
    # Set custom User-Agent if provided
    if user_agent:
        options.add_argument(f"--user-agent={user_agent}")
    
    driver = Chrome(options=options)
    
    # Anti-detection measures
    driver.execute_cdp_cmd('Page.addScriptToEvaluateOnNewDocument', {
        'source': 'Object.defineProperty(navigator, "webdriver", {get: () => undefined})'
    })
    
    return driver


def is_driver_alive(driver) -> bool:
    """Check if the driver is still alive and responsive."""
    try:
        if driver is None:
            return False
        # Try to get the current URL to check if driver is still responsive
        driver.current_url
        return True
    except:
        return False


def is_valid_url(url: str) -> bool:
    """
    Check if a URL is valid for crawling.
    
    Args:
        url: URL to validate
        
    Returns:
        bool: True if valid, False otherwise
    """
    if not url:
        return False
    
    url = url.strip()
    if not url:
        return False
    
    # Must start with http:// or https://
    if not url.startswith("http://") and not url.startswith("https://"):
        return False
    
    return True


def crawling(incoming: queue.Queue, outgoing: queue.Queue, worker_id: int,
             headless: bool = True, user_agent: Optional[str] = None,
             retries: int = 3, timeout: int = 30, provider: str = "unsplash"):
    """
    Crawler worker that navigates to URLs and extracts image metadata.
    
    Args:
        incoming: Queue receiving CrawlRequest objects
        outgoing: Queue for sending CrawlResponse objects
        worker_id: Identifier for this worker thread
        headless: Run browser in headless mode
        user_agent: Custom User-Agent string
        retries: Number of retry attempts on failure
        timeout: Request timeout in seconds
    """
    logger = logging.getLogger(f"crawler-{worker_id}")
    driver = None
    pages_crawled = 0
    images_found = 0
    
    # Select the appropriate extraction function based on provider
    if provider == "pexels":
        from pexels import extract_visible_images as extract_func
    else:
        from unsplash import extract_visible_images as extract_func
    
    while True:
        try:
            # Check if driver needs to be created or recreated
            if not is_driver_alive(driver):
                if driver is not None:
                    logger.warning("Browser became unresponsive, recreating...")
                driver = create_driver(headless=headless, user_agent=user_agent)
                logger.info(f"Browser started (headless={headless})")
            
            value = incoming.get()
            
            # Check for termination signal
            if value is None:
                logger.info(f"Crawler {worker_id} finished: {pages_crawled} pages, {images_found} images found")
                break
            
            # Validate URL before crawling
            if not is_valid_url(value.follow):
                logger.warning(f"Skipping invalid crawl request: {value.follow}")
                continue
            
            max_attempts = retries
            for attempt in range(max_attempts):
                try:
                    driver.get(value.follow)
                    logger.info(f"Crawling: {value.follow} (attempt {attempt + 1})")
                    
                    # Wait for network idle or page load
                    wait_for_network_idle(driver, idle_threshold=2, timeout=timeout)
                    
                    # Extract visible images using provider-specific function
                    data = list(extract_func(driver))
                    
                    pages_crawled += 1
                    images_found += len(data)
                    logger.info(f"Found {len(data)} images")
                    outgoing.put(CrawlResponse(url=value.follow, data=data))
                    break
                    
                except Exception as e:
                    logger.warning(f"Crawl attempt {attempt + 1} failed: {e}")
                    if driver:
                        try:
                            driver.quit()
                        except:
                            pass
                        driver = None
                    
                    if attempt < max_attempts - 1:
                        wait_time = 2 ** attempt
                        logger.info(f"Retrying in {wait_time} seconds...")
                        time.sleep(wait_time)
                    else:
                        logger.error(f"Crawl failed after {max_attempts} attempts: {value.follow}")
                        # Send empty response to avoid hanging
                        outgoing.put(CrawlResponse(url=value.follow, data=[]))
            
        except Exception as e:
            logger.error(f"Unexpected error in crawler: {e}")
            if driver:
                try:
                    driver.quit()
                except:
                    pass
                driver = None
            
            time.sleep(2)
    
    if driver:
        try:
            driver.quit()
            logger.info("Browser closed")
        except Exception as e:
            logger.warning(f"Browser close error: {e}")
    logger.info("Crawler stopped")
