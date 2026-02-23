"""
Pexels-specific image extraction utilities.

This module provides functions for extracting image metadata from
Pexels web pages using Selenium WebDriver.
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
    """Represents image metadata extracted from Pexels."""
    id: Optional[str]
    url: Optional[str]
    code: Optional[str]
    follow: Optional[str]
    tags: Optional[List[str]]
    description: Optional[str]


def _extract_id_from_anchor(element: webdriver.remote.webelement.WebElement) -> Optional[str]:
    """
    Extract photo ID from anchor href.
    
    Args:
        element: WebElement containing the link
        
    Returns:
        Optional[str]: Photo ID if found, None otherwise
    """
    href = element.get_attribute("href")
    if href:
        # Pexels URL pattern: https://www.pexels.com/photo/photo-name-1234567/
        pattern = r"/photo/[^/]+-(\d+)/"
        if found := re.search(pattern, href):
            return found.group(1)
    return None


def _extract_id_from_url(url: str) -> Optional[str]:
    """Extract photo ID from URL."""
    pattern = r"/photo/[^/]+-(\d+)/"
    if found := re.search(pattern, url):
        return found.group(1)
    return None


def _extract_image_from_div(div: webdriver.remote.webelement.WebElement) -> Optional[ImageAttribution]:
    """Extract image from a div wrapper element."""
    try:
        # Find the img element
        img = div.find_element(By.TAG_NAME, "img")
        if not img:
            return None
        
        # Get src or srcset
        src = img.get_attribute("src") or img.get_attribute("srcset")
        if not src:
            return None
        
        # Extract URL from srcset or src
        url = None
        if "srcset" in img.get_attribute("outerHTML"):
            srcset = img.get_attribute("srcset")
            if srcset:
                # Get first URL from srcset
                first_url = srcset.split(",")[0].strip().split()[0]
                if first_url:
                    url = first_url
        if not url:
            url = src
        
        if not url or "placeholder" in url.lower():
            return None
        
        # Get the anchor link (parent or nearby)
        try:
            anchor = div.find_element(By.XPATH, ".//a[contains(@href, '/photo/')]")
            anchor_href = anchor.get_attribute("href") if anchor else None
        except:
            anchor_href = None
        
        # Try to get photo ID
        photo_id = None
        follow = None
        
        if anchor_href:
            photo_id = _extract_id_from_url(anchor_href)
            if photo_id:
                follow = anchor_href
        
        if not photo_id and url:
            # Try to extract from URL
            photo_id = _extract_id_from_url(url)
        
        if not photo_id:
            return None
        
        description = img.get_attribute("alt") or ""
        
        return ImageAttribution(
            id=photo_id,
            url=url,
            code=photo_id,
            follow=follow,
            tags=None,
            description=description
        )
    except Exception:
        return None


def extract_visible_images(driver: webdriver.Chrome) -> Iterator[ImageAttribution]:
    """
    Extract all visible images from the current Pexels page.
    
    Args:
        driver: Selenium WebDriver instance
        
    Yields:
        ImageAttribution: Image attribution data for each visible image
    """
    seen_ids = set()
    
    # Try multiple selectors for Pexels layout
    selectors = [
        # Main gallery items
        "//div[@data-test='photo']",
        "//div[contains(@class, 'PhotoGridItem')]",
        "//div[contains(@class, 'photo-card')]//a[contains(@href, '/photo/')]",
        # Fallback to images in gallery
        "//img[contains(@src, 'pexels')]",
    ]
    
    for selector in selectors:
        try:
            elements = driver.find_elements(By.XPATH, selector)
            for element in elements:
                try:
                    # Try to extract ID from the element
                    href = element.get_attribute("href")
                    if href and "/photo/" in href:
                        photo_id = _extract_id_from_url(href)
                        if photo_id and photo_id not in seen_ids:
                            seen_ids.add(photo_id)
                            
                            src = element.get_attribute("src") or element.get_attribute("currentSrc")
                            if not src:
                                # Try to find img child
                                try:
                                    img = element.find_element(By.TAG_NAME, "img")
                                    src = img.get_attribute("src") or img.get_attribute("currentSrc")
                                except:
                                    pass
                            
                            description = element.get_attribute("alt") or ""
                            
                            yield ImageAttribution(
                                id=photo_id,
                                url=src,
                                code=photo_id,
                                follow=href,
                                tags=None,
                                description=description
                            )
                except Exception:
                    continue
        except Exception:
            continue
    
    # Also try finding all images directly
    try:
        images = driver.find_elements(By.XPATH, "//img[contains(@src, 'pexels')]")
        for img in images:
            try:
                src = img.get_attribute("src") or img.get_attribute("currentSrc")
                if not src or "placeholder" in src.lower():
                    continue
                
                # Try to find parent anchor
                try:
                    anchor = img.find_element(By.XPATH, "./ancestor::a[contains(@href, '/photo/')][1]")
                    href = anchor.get_attribute("href")
                except:
                    href = None
                
                photo_id = None
                if href:
                    photo_id = _extract_id_from_url(href)
                
                if not photo_id:
                    continue
                
                if photo_id not in seen_ids:
                    seen_ids.add(photo_id)
                    description = img.get_attribute("alt") or ""
                    
                    yield ImageAttribution(
                        id=photo_id,
                        url=src,
                        code=photo_id,
                        follow=href,
                        tags=None,
                        description=description
                    )
            except Exception:
                continue
    except Exception:
        pass


def get_photo_download_url(photo_id: str, width: int = 800) -> str:
    """
    Get the direct download URL for a Pexels photo.
    
    Args:
        photo_id: Pexels photo ID
        width: Desired width (0 for original/full size)
        
    Returns:
        str: Direct photo URL
    """
    # Pexels photo URL format - use w=0 for original size
    if width == 0:
        return f"https://images.pexels.com/photos/{photo_id}/pexels-photo-{photo_id}.jpeg?auto=compress&cs=tinysrgb"
    return f"https://images.pexels.com/photos/{photo_id}/pexels-photo-{photo_id}.jpeg?auto=compress&cs=tinysrgb&w={width}"
