"""
Lightweight profiling utilities built on pyinstrument 5.x.

Provides minimal, reusable decorators and context managers to profile code,
save HTML and .pyisession artifacts, and print concise summaries via logging.
Designed to be project-agnostic and easy to extend over time.
"""

import functools
import time
import logging
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Union

try:
    import pyinstrument
    PYINSTRUMENT_AVAILABLE = True
except ImportError:
    PYINSTRUMENT_AVAILABLE = False
    logging.getLogger(__name__).warning(
        "pyinstrument not available. Install with: pip install pyinstrument"
    )
    logging.getLogger(__name__).warning("Falling back to basic timing functionality.")

logger = logging.getLogger(__name__)


class Profiler:
    """Minimal profiling utilities for pyinstrument 5.x.
    
    Provides:
    - Function decorator: profile_function
    - Block context: profile_block
    - Session context and controls: session, start_session, stop_session
    - Saved outputs: HTML and .pyisession
    """
    
    def __init__(self,
                 enabled: bool = True,
                 output_dir: Optional[str] = None,
                 subdir: Optional[str] = None):
        """
        Initialize the profiler.
        
        Args:
            enabled: Whether profiling is active
            output_dir: Base directory to save profile files (default: current dir)
            subdir: Optional subdirectory name to create under output_dir
        """
        self.enabled = enabled and PYINSTRUMENT_AVAILABLE
        base_dir = Path(output_dir) if output_dir else Path.cwd()
        
        # Determine subdirectory
        effective_subdir = self._sanitize_label(subdir) if subdir else None
        # Create structure: output_dir/(subdir)/profiling
        if effective_subdir:
            self.output_dir = base_dir / effective_subdir / "profiling"
        else:
            self.output_dir = base_dir / "profiling"
            
        self.output_dir.mkdir(parents=True, exist_ok=True)
        # Concurrency guard for session lifecycle
        self._lock: threading.Lock = threading.Lock()
        self._active_profilers: Dict[str, Any] = {}
    
    def _sanitize_label(self, label: str) -> str:
        """Return a filesystem-safe directory name for a label."""
        return label.replace(' ', '_').replace(',', '').replace("'", "").replace('"', '').replace('/', '_').replace('\\', '_').lower()
    
    def _create_profiler(self):
        """Create a pyinstrument 5.x profiler instance."""
        if not PYINSTRUMENT_AVAILABLE:
            raise RuntimeError("pyinstrument not available")
        
        try:
            import pyinstrument
            return pyinstrument.Profiler()
        except Exception as e:
            raise RuntimeError(f"Failed to create profiler: {e}")
    
    def profile_function(
        self,
        save_to: Optional[str] = None,
        print_stats: bool = True,
        html_report: bool = True,
    ):
        """Decorator to profile a function.
        
        Args:
            save_to: Base filename for saved outputs.
            print_stats: Log stats after execution.
            html_report: Also write an HTML report.
        """
        def decorator(func: Callable) -> Callable:
            if not self.enabled:
                return func
            
            @functools.wraps(func)
            def wrapper(*args, **kwargs):
                profiler = self._create_profiler()
                profiler.start()
                
                try:
                    result = func(*args, **kwargs)
                    return result
                finally:
                    profiler.stop()
                    
                    # Save results if requested
                    if save_to:
                        filepath = self.output_dir / save_to
                        self._save_profile_results(profiler, filepath, html_report)
                        logger.info(f"Profile saved to: {filepath}")
                    
                    if print_stats:
                        self._print_stats(func.__name__, profiler)
            
            return wrapper
        return decorator
    
    @contextmanager
    def profile_block(
        self,
        name: str,
        save_to: Optional[str] = None,
        print_stats: bool = True,
        html_report: bool = True,
    ):
        """Context manager to profile a code block.
        
        Args:
            name: Label for the block.
            save_to: Base filename for saved outputs.
            print_stats: Log stats after execution.
            html_report: Also write an HTML report.
        """
        if not self.enabled:
            yield
            return
        
        profiler = self._create_profiler()
        profiler.start()
        
        try:
            yield
        finally:
            profiler.stop()
            
            if save_to:
                filepath = self.output_dir / save_to
                self._save_profile_results(profiler, filepath, html_report)
                logger.info(f"Profile saved to: {filepath}")
            
            if print_stats:
                self._print_stats(name, profiler)
    
    @contextmanager
    def session(
        self,
        session_name: str,
        save_to: Optional[str] = None,
        print_stats: bool = True,
        html_report: bool = True,
    ):
        """Context manager for a profiling session."""
        if not self.enabled:
            yield
            return
            
        if session_name in self._active_profilers:
            logger.warning(f"Session '{session_name}' already active")
            
        try:
            self.start_session(session_name)
            yield
        finally:
            self.stop_session(session_name, save_to=save_to, print_stats=print_stats, html_report=html_report)
    
    def start_session(self, session_name: str):
        """Start a profiling session that can be stopped later."""
        if not self.enabled:
            return
        
        with self._lock:
            if session_name in self._active_profilers:
                logger.warning(f"Session '{session_name}' already active")
                return
            profiler = self._create_profiler()
            profiler.start()
            self._active_profilers[session_name] = profiler
        logger.info(f"Started profiling session: {session_name}")
    
    def stop_session(self, session_name: str, save_to: Optional[str] = None, print_stats: bool = True, html_report: bool = True):
        """Stop a profiling session and analyze results."""
        if not self.enabled:
            logger.error(f"No active session: {session_name}")
            return
            
        with self._lock:
            profiler = self._active_profilers.pop(session_name, None)
            
        if profiler is None:
            logger.error(f"No active session: {session_name}")
            return
            
        profiler.stop()
        
        if save_to:
            filepath = self.output_dir / save_to
            self._save_profile_results(profiler, filepath, html_report)
            logger.info(f"Session profile saved to: {filepath}")
        
        if print_stats:
            self._print_stats(session_name, profiler)
        
        logger.info(f"Stopped profiling session: {session_name}")
        return profiler
    
    def _save_profile_results(self, profiler, filepath: Path, html_report: bool = True):
        """Save profile results to files."""
        try:
            # Save HTML report
            if html_report:
                html_file = filepath.with_suffix('.html')
                profiler.write_html(str(html_file))
                logger.info(f"HTML report: {html_file}")
            
            # Save session file for later analysis
            session_file = filepath.with_suffix('.pyisession')
            try:
                if hasattr(profiler, 'last_session') and profiler.last_session:
                    profiler.last_session.save(str(session_file))
                    logger.info(f"Session file: {session_file}")
                else:
                    try:
                        profiler.save(str(session_file))
                        logger.info(f"Session file: {session_file}")
                    except Exception:
                        if hasattr(profiler, 'session') and profiler.session:
                            profiler.session.save(str(session_file))
                            logger.info(f"Session file: {session_file}")
                        else:
                            logger.warning("Could not save session file")
            except Exception as save_error:
                logger.warning(f"Could not save session file: {save_error}")
                    
        except Exception as e:
            logger.warning(f"Error saving profile results: {e}")
    
    def _get_profiler_output(self, profiler) -> str:
        """Return formatted profiler output text."""
        try:
            # Try to get console output with current settings
            return profiler.output_text(color=True)
        except Exception as e:
            try:
                # Fallback to basic output
                return profiler.output_text()
            except Exception:
                # Last resort - return basic info
                return f"Profile data available but output formatting failed: {e}"
    
    def _print_stats(self, name: str, profiler):
        """Log stats for a profiling run."""
        logger.info(f"Profile Results for {name}")
        logger.info("=" * 50)
        
        # Print console output
        output = self._get_profiler_output(profiler)
        logger.info(output)
    
    @staticmethod
    def analyze_profile_file(filepath: Union[str, Path]):
        """Analyze a saved .pyisession file (pyinstrument 5.x)."""
        if not PYINSTRUMENT_AVAILABLE:
            logger.error("pyinstrument not available. Cannot analyze profile files.")
            return
            
        try:
            from pyinstrument.session import Session
            session = Session.load(str(filepath))
            if session is None:
                logger.error(f"Could not load profile file: {filepath}")
                return
                
            logger.info(f"Analyzing Profile: {filepath}")
            logger.info("=" * 60)
            
            # Basic stats
            total_seconds = float(getattr(session, 'duration', 0.0))
            logger.info(f"Profile Summary:")
            logger.info(f"  Total duration: {total_seconds*1000.0:.1f}ms")
            
            # Print the pyinstrument text output
            try:
                # Use the session's built-in text formatting
                logger.info(session)
            except Exception as e:
                logger.info(f"Could not format session text output: {e}")
                
        except FileNotFoundError:
            logger.error(f"Profile file not found: {filepath}")
        except Exception as e:
            logger.error(f"Error analyzing profile: {e}")


# Global profiler instance
profiler = Profiler(enabled=False)  # Disabled by default


def enable_profiling(output_dir: Optional[str] = None, subdir: Optional[str] = None):
    """Enable global profiling."""
    global profiler
    if not PYINSTRUMENT_AVAILABLE:
        logger.warning("pyinstrument not available. Profiling will be disabled.")
        return
        
    profiler.enabled = True
    
    if output_dir or subdir:
        base_dir = Path(output_dir) if output_dir else Path.cwd()
        if subdir:
            sanitized = profiler._sanitize_label(subdir)
            profiler.output_dir = base_dir / sanitized / "profiling"
        else:
            profiler.output_dir = base_dir / "profiling"
        profiler.output_dir.mkdir(parents=True, exist_ok=True)
    
    logger.info(f"Profiling enabled (output: {profiler.output_dir})")


def disable_profiling():
    """Disable global profiling."""
    global profiler
    profiler.enabled = False
    logger.info("Profiling disabled")


# Convenience decorators using global profiler
def profile(save_to: Optional[str] = None, print_stats: bool = True, html_report: bool = True):
    """Convenience decorator using global profiler."""
    return profiler.profile_function(save_to=save_to, print_stats=print_stats, html_report=html_report)


def timed_operation(operation_name: str):
    """Simple timing decorator for quick performance checks."""
    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            start_time = time.perf_counter()
            try:
                result = func(*args, **kwargs)
                return result
            finally:
                duration = time.perf_counter() - start_time
                logger.info(f"{operation_name}: {duration:.3f}s")
        return wrapper
    return decorator


# Context manager aliases
profile_block = profiler.profile_block
start_session = profiler.start_session
stop_session = profiler.stop_session
analyze_profile = Profiler.analyze_profile_file
