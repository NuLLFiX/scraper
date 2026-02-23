"""
Storage module for persisting scraped data.

This module handles persistent storage of visited URLs, downloaded images,
and queue management using JSON files.
"""
import os
import os.path
import itertools
import urllib.parse
import threading
from functools import lru_cache

import json
import time

from typing import Any
from typing import Set
from typing import Dict
from typing import List
from typing import Tuple
from typing import Callable
from typing import Optional
from typing import Iterator


class FileVersion:
    """Represents a versioned file with optional flags."""
    
    def __init__(self, version: str, flags: List[str]):
        self._version = version
        self._flags = flags

    def __str__(self) -> str:
        return f"{self._version}+{''.join(sorted(self._flags))}" if self._flags else self._version

    def get_version(self) -> str:
        return self._version

    def get_flags(self) -> str:
        return self._flags

    def is_newer(self, challenger: "FileVersion") -> bool:
        if self._version > challenger._version:
            return True

        if self._version < challenger._version:
            return False

        for flag in challenger._flags:
            if flag not in self._flags:
                return False

        return True


def create_if_absent(path: str) -> None:
    """Create directory if it doesn't exist."""
    os.makedirs(path, exist_ok=True)


def list_directory(path: str) -> Iterator[Tuple[str, FileVersion]]:
    """Recursively list files in a directory."""
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.is_file():
                filename, extension = os.path.splitext(entry.name)
                version, flags = (extension.split("+") + [""])[0:2]
                yield (filename, FileVersion(version, flags))
            elif entry.is_dir():
                yield from list_directory(entry.path)


def rewrite_url(url: str, width: int) -> str:
    """Rewrite image URL to request specific width."""
    parsed = urllib.parse.urlparse(url)
    params = urllib.parse.parse_qs(parsed.query)
    
    # If width is 0, remove width parameter to get original/full size
    if width == 0:
        params.pop("w", None)
        encoded = urllib.parse.urlencode(params, doseq=True)
        return urllib.parse.urlunparse(
            (parsed.scheme, parsed.netloc, parsed.path, parsed.params, encoded, parsed.fragment)
        )
    
    params["w"] = [str(width)]
    encoded = urllib.parse.urlencode(params, doseq=True)

    return urllib.parse.urlunparse(
        (parsed.scheme, parsed.netloc, parsed.path, parsed.params, encoded, parsed.fragment)
    )


class Storage:
    """
    Persistent storage manager for scraped data.
    
    Provides caching, versioning, and batch operations for
    managing visited URLs and downloaded images.
    """
    
    # Class-level cache for metadata (shared across instances)
    _metadata_cache: Dict[str, Dict[str, Any]] = {}
    _cache_lock = threading.Lock()
    
    def __init__(
        self, root: str, visited: Dict[str, FileVersion], 
        downloaded: Dict[str, Set[str]], versions: Dict[str, int]
    ):
        self._root = root
        self._visited = visited
        self._downloaded = downloaded
        self._versions = versions

    @staticmethod
    def open(root: str, widths: Tuple[int]) -> "Storage":
        """
        Open or create a storage instance.
        
        Args:
            root: Root directory for storage
            widths: Tuple of image widths to track
            
        Returns:
            Storage: New storage instance
        """
        create_if_absent(root)
        create_if_absent(os.path.join(root, "queue"))
        create_if_absent(os.path.join(root, "visited"))
        create_if_absent(os.path.join(root, "downloaded"))

        for width in widths:
            create_if_absent(os.path.join(root, "downloaded", str(width)))

        explore_downloaded = lambda width: set(
            [filename for filename, _ in list_directory(os.path.join(root, "downloaded", width))]
        )

        visited = {filename: extension for filename, extension in list_directory(os.path.join(root, "visited"))}
        downloaded = {str(width): explore_downloaded(str(width)) for width in widths}

        versions = {
            key: sum(1 for _ in group)
            for key, group in itertools.groupby(sorted(map(lambda x: str(x), visited.values())))
        }

        return Storage(root, visited, downloaded, versions)

    def is_visited(self, id: str) -> bool:
        """Check if an image ID has been visited."""
        return id in self._visited

    def visited_count(self, version: Optional[str] = None) -> int:
        """Get count of visited images."""
        return self._versions[version] if version is not None else len(self._visited)

    def downloaded_count(self, width: int) -> int:
        """Get count of downloaded images for a width."""
        return len(self._downloaded[str(width)])

    def get_versions(self) -> List[str]:
        """Get list of all versions."""
        return sorted([version for version in self._versions.keys()])

    def _get_metadata_cached(self, id: str, filepath: str) -> Optional[Dict[str, Any]]:
        """
        Get metadata with caching.
        
        Args:
            id: Image ID
            filepath: Path to metadata file
            
        Returns:
            Optional[Dict]: Cached metadata or None
        """
        cache_key = f"{self._root}:{id}"
        
        # Check in-memory cache first
        with self._cache_lock:
            if cache_key in self._metadata_cache:
                return self._metadata_cache[cache_key]
        
        # Load from file
        try:
            with open(filepath, "r") as file:
                data = json.load(file)
                # Cache the result
                with self._cache_lock:
                    self._metadata_cache[cache_key] = data
                return data
        except (FileNotFoundError, json.JSONDecodeError):
            return None

    def get_downloadable(
        self, count: int, width: int, ignorable: Optional[Set[str]] = None
    ) -> Iterator[Tuple[str, str]]:
        """
        Get list of images available for download.
        
        Args:
            count: Maximum number to return
            width: Image width
            ignorable: Set of IDs to ignore
            
        Yields:
            Tuple of (image_id, image_url)
        """
        for index, id in enumerate(list(self._visited.keys() - self._downloaded[str(width)])):
            if index < count and (not ignorable or id not in ignorable):
                filename = f"{id}{self._visited[id]}"
                filepath = os.path.join(self._root, "visited", id[0:4], filename)

                try:
                    # Use cached metadata
                    data = self._get_metadata_cached(id, filepath)
                    if data and "url" in data:
                        yield id, rewrite_url(data["url"], width)
                except Exception:
                    # Remove from visited if file is corrupted
                    if id in self._visited:
                        del self._visited[id]
                    try:
                        os.remove(filepath)
                    except OSError:
                        pass

    def set_visited(
        self,
        id: str,
        url: str,
        flags: str,
        kwargs: Dict[str, Any],
        merge: Callable[[Dict[str, Any], Dict[str, Any]], Tuple[Dict[str, Any], str]],
    ) -> bool:
        """
        Mark an image as visited.
        
        Args:
            id: Image ID
            url: Image URL
            flags: Version flags
            kwargs: Additional metadata
            merge: Function to merge previous and new metadata
            
        Returns:
            bool: True if newly visited, False if already processed
        """
        version = ".v5"
        previous: Optional[Dict[str, Any]] = None

        if id in self._visited and self._visited[id].is_newer(FileVersion(version, flags)):
            return False

        if id in self._visited:
            previous = self._get_metadata_cached(
                id, 
                os.path.join(self._root, "visited", id[0:4], f"{id}{self._visited[id]}")
            )

        data: Dict[str, Any] = {"url": url, **kwargs}
        data, flags = merge(previous, data) if previous else (data, flags)
        current = FileVersion(version, flags)

        create_if_absent(os.path.join(self._root, "visited", id[0:4]))
        
        cache_key = f"{self._root}:{id}"
        filepath = os.path.join(self._root, "visited", id[0:4], f"{id}{current}")
        with open(filepath, "w") as file:
            json.dump(data, file, indent=4)
        
        # Update cache
        with self._cache_lock:
            self._metadata_cache[cache_key] = data

        if previous and str(self._visited[id]) != str(current):
            old_path = os.path.join(self._root, "visited", id[0:4], f"{id}{self._visited[id]}")
            try:
                os.remove(old_path)
            except OSError:
                pass
            self._versions[str(self._visited[id])] -= 1

        if previous:
            if not self._versions[str(self._visited[id])]:
                del self._versions[str(self._visited[id])]

        if str(current) not in self._versions:
            self._versions[str(current)] = 0

        self._visited[id] = current
        self._versions[str(current)] += 1

        return True

    def set_downloaded(self, width: int, id: str, data: bytes) -> None:
        """
        Save a downloaded image.
        
        Args:
            width: Image width
            id: Image ID
            data: Image binary data
        """
        create_if_absent(os.path.join(self._root, "downloaded", str(width), id[0:4]))
        filepath = os.path.join(self._root, "downloaded", str(width), id[0:4], f"{id}.png")
        with open(filepath, "wb") as file:
            self._downloaded[str(width)].add(id)
            file.write(data)

    def push_batch(self, batch: Dict[str, str]) -> None:
        """
        Add a batch of URLs to the queue.
        
        Args:
            batch: Dictionary of image_id -> follow_url
        """
        filename = str(int(time.time()))[0:9]
        filepath = os.path.join(self._root, "queue", filename[0:7], filename)

        create_if_absent(os.path.join(self._root, "queue", filename[0:7]))

        if os.path.exists(filepath):
            with open(filepath, "r") as file:
                existing = json.load(file)
                batch = batch | existing

        with open(filepath, "w") as file:
            json.dump(batch, file, indent=4)

    def pop_batch(self) -> Optional[Dict[str, str]]:
        """
        Get the next batch of URLs from the queue.
        
        Returns:
            Optional[Dict]: Batch of URLs or None if queue is empty
        """
        def list_files_in_dir(path: str) -> Optional[Dict[str, str]]:
            try:
                with os.scandir(path) as entries:
                    for entry in entries:
                        if entry.is_file():
                            try:
                                with open(entry.path, "r") as file:
                                    content = json.load(file)
                                os.remove(entry.path)
                                return content
                            except (IOError, OSError, PermissionError, json.JSONDecodeError):
                                continue
                        if entry.is_dir():
                            if result := list_files_in_dir(entry.path):
                                return result
                            try:
                                os.rmdir(entry.path)
                            except OSError:
                                pass
            except (IOError, OSError):
                pass
            return None

        return list_files_in_dir(os.path.join(self._root, "queue"))
    
    @classmethod
    def clear_cache(cls) -> None:
        """Clear the metadata cache."""
        with cls._cache_lock:
            cls._metadata_cache.clear()
