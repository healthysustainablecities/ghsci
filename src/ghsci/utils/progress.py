"""
Progress indicators for downloads and processing.
"""

import sys
import time
from typing import Optional, Callable
import logging

logger = logging.getLogger(__name__)

class ProgressIndicator:
    """Progress indicator for downloads and processing."""
    
    def __init__(self, total: int, description: str = "Processing", 
                 unit: str = "item", enabled: bool = True):
        self.total = total
        self.description = description
        self.unit = unit
        self.enabled = enabled
        self.current = 0
        self.start_time = time.time()
        self.last_update = 0
        
    def update(self, value: int = 1):
        """Update progress."""
        if not self.enabled:
            return
            
        self.current += value
        now = time.time()
        
        # Only update every 0.1 seconds to avoid spam
        if now - self.last_update < 0.1:
            return
            
        self.last_update = now
        
        if self.total > 0:
            percentage = (self.current / self.total) * 100
            elapsed = now - self.start_time
            
            if self.current > 0:
                rate = self.current / elapsed
                remaining = (self.total - self.current) / rate
                eta = self._format_time(remaining)
            else:
                eta = "--:--"
            
            bar_length = 30
            filled_length = int(bar_length * self.current // self.total)
            bar = '█' * filled_length + '░' * (bar_length - filled_length)
            
            sys.stdout.write(f'\r{self.description}: |{bar}| {percentage:.1f}% '
                           f'{self.current}/{self.total} {self.unit} '
                           f'ETA: {eta}')
            sys.stdout.flush()
    
    def finish(self):
        """Mark progress as complete."""
        if not self.enabled:
            return
            
        elapsed = time.time() - self.start_time
        sys.stdout.write(f'\r{self.description}: |{'█' * 30}| 100.0% '
                       f'{self.total}/{self.total} {self.unit} '
                       f'Completed in {self._format_time(elapsed)}\n')
        sys.stdout.flush()
    
    def _format_time(self, seconds: float) -> str:
        """Format time in human-readable format."""
        if seconds < 60:
            return f"{seconds:.0f}s"
        elif seconds < 3600:
            return f"{seconds/60:.0f}m{seconds%60:.0f}s"
        else:
            hours = int(seconds // 3600)
            minutes = int((seconds % 3600) // 60)
            return f"{hours}h{minutes:02d}m"

class DownloadProgress:
    """Progress indicator specifically for downloads."""
    
    def __init__(self, total_size: Optional[int] = None, 
                 description: str = "Downloading", enabled: bool = True):
        self.total_size = total_size
        self.description = description
        self.enabled = enabled
        self.downloaded = 0
        self.start_time = time.time()
        self.last_update = 0
        
    def update(self, bytes_downloaded: int):
        """Update download progress."""
        if not self.enabled:
            return
            
        self.downloaded += bytes_downloaded
        now = time.time()
        
        if now - self.last_update < 0.5:  # Update every 0.5 seconds
            return
            
        self.last_update = now
        
        if self.total_size:
            percentage = (self.downloaded / self.total_size) * 100
            elapsed = now - self.start_time
            
            if elapsed > 0:
                speed = self.downloaded / elapsed
                if self.total_size > 0:
                    remaining = self.total_size - self.downloaded
                    eta_seconds = remaining / speed
                    eta = self._format_time(eta_seconds)
                else:
                    eta = "--:--"
                
                size_str = self._format_size(self.downloaded)
                total_str = self._format_size(self.total_size)
                speed_str = self._format_size(speed) + "/s"
                
                bar_length = 20
                filled_length = int(bar_length * self.downloaded // self.total_size)
                bar = '█' * filled_length + '░' * (bar_length - filled_length)
                
                sys.stdout.write(f'\r{self.description}: |{bar}| {percentage:.1f}% '
                               f'{size_str}/{total_str} {speed_str} ETA: {eta}')
            else:
                size_str = self._format_size(self.downloaded)
                sys.stdout.write(f'\r{self.description}: {size_str} downloaded...')
        else:
            size_str = self._format_size(self.downloaded)
            sys.stdout.write(f'\r{self.description}: {size_str} downloaded...')
        
        sys.stdout.flush()
    
    def finish(self):
        """Mark download as complete."""
        if not self.enabled:
            return
            
        elapsed = time.time() - self.start_time
        size_str = self._format_size(self.downloaded)
        speed_str = self._format_size(self.downloaded / elapsed) + "/s"
        
        sys.stdout.write(f'\r{self.description}: {size_str} completed at {speed_str}\n')
        sys.stdout.flush()
    
    def _format_size(self, bytes_size: float) -> str:
        """Format size in human-readable format."""
        if bytes_size < 1024:
            return f"{bytes_size:.0f}B"
        elif bytes_size < 1024 * 1024:
            return f"{bytes_size/1024:.1f}KB"
        elif bytes_size < 1024 * 1024 * 1024:
            return f"{bytes_size/(1024*1024):.1f}MB"
        else:
            return f"{bytes_size/(1024*1024*1024):.1f}GB"
    
    def _format_time(self, seconds: float) -> str:
        """Format time in human-readable format."""
        if seconds < 60:
            return f"{seconds:.0f}s"
        elif seconds < 3600:
            return f"{seconds/60:.0f}m{seconds%60:.0f}s"
        else:
            hours = int(seconds // 3600)
            minutes = int((seconds % 3600) // 60)
            return f"{hours}h{minutes:02d}m"

class SilentProgress:
    """Silent progress indicator for non-interactive use."""
    
    def __init__(self, *args, **kwargs):
        pass
    
    def update(self, *args, **kwargs):
        pass
    
    def finish(self):
        pass

def get_progress_indicator(total: int, description: str = "Processing", 
                          unit: str = "item", enabled: bool = True):
    """Get appropriate progress indicator based on environment."""
    if not enabled or not sys.stdout.isatty():
        return SilentProgress()
    return ProgressIndicator(total, description, unit, enabled)

def get_download_progress(total_size: Optional[int] = None, 
                         description: str = "Downloading", 
                         enabled: bool = True):
    """Get appropriate download progress indicator."""
    if not enabled or not sys.stdout.isatty():
        return SilentProgress()
    return DownloadProgress(total_size, description, enabled)