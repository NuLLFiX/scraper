"""
Unsplash-specific image extraction utilities.

This module provides functions for extracting image metadata from
Unsplash web pages using Selenium WebDriver.
"""
import re
import time
from typing import List, Iterator, Optional

from dataclasses import dataclass

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.remote.webelement import WebElement
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC


@dataclass
class ImageAttribution:
    """Represents image metadata extracted from Unsplash."""
    id: Optional[str]
    url: Optional[str]
    code: Optional[str]
    follow: Optional[str]
    tags: Optional[List[str]]
    description: Optional[str]


def _extract_id(element: WebElement) -> Optional[str]:
    """
    Extract 11-character photo code from link href.
    
    Args:
        element: WebElement containing the link
        
    Returns:
        Optional[str]: Photo ID if found, None otherwise
    """
    href = element.get_attribute("href")
    if href:
        pattern = r"/photos/(?P<id>[^/?]{11})"
        if found := re.search(pattern, href):
            return found.group("id")
    return None


def _extract_tags(driver: webdriver.Chrome) -> List[str]:
    """
    Extract related tags from the current page.
    
    Args:
        driver: Selenium WebDriver instance
        
    Returns:
        List[str]: List of tag names
    """
    xpath1 = "//*[contains(text(), 'Related tags')]/following-sibling::div[1]/div/a[@title and @href]"
    xpath2 = "//h3[contains(text(), 'Views')]/../../../following-sibling::div/a[@title and @href]"

    data1 = [e.text for e in driver.find_elements(By.XPATH, xpath1)]
    data2 = [e.text for e in driver.find_elements(By.XPATH, xpath2)]

    return data1 if data1 else data2


def _extract_from_srcset(element: WebElement) -> Optional[ImageAttribution]:
    """Try to extract image from srcset attribute."""
    srcset = element.get_attribute("srcset")
    if not srcset:
        return None
    
    # Extract all image URLs from srcset
    urls = [url.strip() for url in srcset.split(',')]
    
    # Find the first valid Unsplash image URL
    for url in urls:
        # Remove any size specifiers (e.g., " 1920w")
        url = url.split()[0]
        
        # Check if this is a valid Unsplash image URL
        if url.startswith("https://images.unsplash.com/photo-"):
            # Extract image ID from the URL
            pattern = r"https://images\.unsplash\.com/photo-(?P<id>[^?&\s]+)"
            match = re.search(pattern, url)
            if match:
                img_id = match.group("id")
                
                # Try to get follow URL from ancestor link
                links = element.find_elements(By.XPATH, ".//ancestor::a[1]")
                follow = None
                code = None
                
                if links:
                    code = _extract_id(links[0])
                    if code:
                        follow = f"https://unsplash.com/photos/{code}"
                
                description = element.get_attribute("alt")
                
                return ImageAttribution(
                    id=img_id,
                    url=url,
                    code=code,
                    follow=follow,
                    tags=None,
                    description=description
                )
    
    return None


def _extract_from_src(element: WebElement) -> Optional[ImageAttribution]:
    """Try to extract image from src attribute."""
    src = element.get_attribute("src")
    if not src:
        return None
    
    # Check if this is a valid Unsplash image URL
    if "images.unsplash.com" in src:
        # Extract image ID from the URL
        pattern = r"https://images\.unsplash\.com/photo-(?P<id>[^?&\s]+)"
        match = re.search(pattern, src)
        if match:
            img_id = match.group("id")
            
            # Try to get follow URL from ancestor link
            links = element.find_elements(By.XPATH, ".//ancestor::a[1]")
            follow = None
            code = None
            
            if links:
                code = _extract_id(links[0])
                if code:
                    follow = f"https://unsplash.com/photos/{code}"
            
            description = element.get_attribute("alt")
            
            return ImageAttribution(
                id=img_id,
                url=src,
                code=code,
                follow=follow,
                tags=None,
                description=description
            )
    
    return None


def _extract_from_style(element: WebElement) -> Optional[ImageAttribution]:
    """Try to extract image from background-image style."""
    style = element.get_attribute("style")
    if not style:
        return None
    
    # Look for url() in style
    pattern = r"url\(['\"]?(https://images\.unsplash\.com/[^'\"\)]+)['\"]?\)"
    match = re.search(pattern, style)
    if match:
        url = match.group(1)
        
        # Extract image ID
        id_pattern = r"https://images\.unsplash\.com/photo-(?P<id>[^?&\s]+)"
        id_match = re.search(id_pattern, url)
        if id_match:
            img_id = id_match.group("id")
            
            # Try to get follow URL from ancestor link
            links = element.find_elements(By.XPATH, ".//ancestor::a[1]")
            follow = None
            code = None
            
            if links:
                code = _extract_id(links[0])
                if code:
                    follow = f"https://unsplash.com/photos/{code}"
            
            description = element.get_attribute("alt") or element.get_attribute("title")
            
            return ImageAttribution(
                id=img_id,
                url=url,
                code=code,
                follow=follow,
                tags=None,
                description=description
            )
    
    return None


def _extract_from_figure(driver: webdriver.Chrome) -> Iterator[ImageAttribution]:
    """Try to extract images from figure elements (new Unsplash layout)."""
    # Try different selectors for the new Unsplash layout
    selectors = [
        "//figure//img",
        "//div[@data-test='photo']//img",
        "//a[@data-test='photo-link']//img",
        "//img[contains(@src, 'unsplash.com')]",
    ]
    
    for selector in selectors:
        elements = driver.find_elements(By.XPATH, selector)
        for element in elements:
            # Try multiple extraction methods
            attr = _extract_from_srcset(element)
            if attr and attr.id and attr.url:
                yield attr
                continue
            
            attr = _extract_from_src(element)
            if attr and attr.id and attr.url:
                yield attr
                continue


def _scroll_page(driver: webdriver.Chrome) -> None:
    """Scroll down the page to load more images."""
    # Scroll down to load more content
    driver.execute_script("window.scrollBy(0, 1000);")
    time.sleep(1)


def extract_visible_images(driver: webdriver.Chrome) -> Iterator[ImageAttribution]:
    """
    Extract all visible images from the current page.
    
    Args:
        driver: Selenium WebDriver instance
        
    Yields:
        ImageAttribution: Image attribution data for each visible image
    """
    seen_ids = set()
    
    # Try different extraction methods
    extraction_methods = [
        # Method 1: Standard img with srcset
        lambda: driver.find_elements(By.XPATH, "//img[@srcset]"),
        # Method 2: img with src
        lambda: driver.find_elements(By.XPATH, "//img[@src and contains(@src, 'unsplash')]"),
        # Method 3: images in anchor tags
        lambda: driver.find_elements(By.XPATH, "//a[contains(@href, '/photos/')]//img"),
        # Method 4: figure images
        lambda: driver.find_elements(By.XPATH, "//figure//img"),
    ]
    
    for get_elements in extraction_methods:
        try:
            elements = get_elements()
            for element in elements:
                # Try srcset first
                attr = _extract_from_srcset(element)
                if attr and attr.id and attr.url:
                    if attr.id not in seen_ids:
                        seen_ids.add(attr.id)
                        yield attr
                    continue
                
                # Try src
                attr = _extract_from_src(element)
                if attr and attr.id and attr.url:
                    if attr.id not in seen_ids:
                        seen_ids.add(attr.id)
                        yield attr
                    continue
                
                # Try style
                attr = _extract_from_style(element)
                if attr and attr.id and attr.url:
                    if attr.id not in seen_ids:
                        seen_ids.add(attr.id)
                        yield attr
        except Exception:
            continue
    
    # Also try scrolling and extracting more
    try:
        _scroll_page(driver)
        # Try again after scroll
        for get_elements in extraction_methods:
            try:
                elements = get_elements()
                for element in elements:
                    attr = _extract_from_srcset(element) or _extract_from_src(element)
                    if attr and attr.id and attr.url:
                        if attr.id not in seen_ids:
                            seen_ids.add(attr.id)
                            yield attr
            except Exception:
                continue
    except Exception:
        pass
