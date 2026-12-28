"""
Handler for tracking pending tool executions and their results.
Uses in-memory storage with asyncio Futures for synchronous tool execution.
"""
import asyncio
import contextvars
import logging
import time
from typing import Dict, Any, Optional, Tuple
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

# Contextvars for threading tool_use_id and session_id through async call chain
# Set by execute_single_tool in app.py, read by wait_for_tool_result to store metadata
_current_tool_use_id = contextvars.ContextVar('current_tool_use_id', default=None)
_current_session_id = contextvars.ContextVar('current_session_id', default=None)

class ToolResultHandler:
    """Manages pending tool executions and their results."""

    # How long after a timeout a late device result can still be claimed.
    LATE_RESULT_WINDOW_SECONDS = 120.0

    def __init__(self):
        # Requests the server stopped waiting for: request_id -> {tool_use_id, session_id, at, ...}.
        # A timeout only means the server gave up; the phone may still finish and report
        # (2026-12-13: a send reported success 3 s after its 8 s timeout). Kept so that
        # late result can be applied instead of dropped as an "unknown request".
        self._timed_out: Dict[str, Dict[str, Any]] = {}
        # Late results already applied: tool_use_id -> (result, at). The turn may still be about to
        # store the timeout it got earlier; it uses this instead.
        self._late_results: Dict[str, Tuple[Dict[str, Any], float]] = {}
        # Maps request_id to asyncio.Future
        self.pending_executions: Dict[str, asyncio.Future] = {}
        # Track creation time for cleanup
        self.execution_times: Dict[str, datetime] = {}
        # Deadline-based timeout tracking (monotonic clock)
        self._deadlines: Dict[str, float] = {}
        # Metadata for mapping request_id -> {tool_use_id, session_id}
        self._metadata: Dict[str, Dict[str, Optional[str]]] = {}
        # Commands the phone never acknowledged: request_id -> (error text, seconds waited)
        self._unconfirmed: Dict[str, Tuple[str, float]] = {}

    def mark_unconfirmed(self, request_id: str, error: str, waited: float) -> None:
        """The phone never acknowledged this command, so waiting out the tool's timeout is
        pointless: wait_for_tool_result() returns `error` as a timeout at once. A result that
        has already arrived still wins, and a later one is handled like any late result."""
        self._unconfirmed[request_id] = (error, waited)

    def register_pending_tool(self, request_id: str, tool_name: str = "") -> None:
        """
        Pre-register a pending execution before the command is sent to the device,
        so a reply that arrives before wait_for_tool_result() runs is not dropped
        as an "unknown request". wait_for_tool_result() reuses the Future created here.
        """
        if request_id in self.pending_executions:
            return
        self.pending_executions[request_id] = asyncio.get_event_loop().create_future()
        self.execution_times[request_id] = datetime.now()
        logger.debug(f"Registered pending tool {tool_name or '?'} (request_id: {request_id})")

    async def wait_for_tool_result(self, request_id: str, timeout: float = 10.0) -> Dict[str, Any]:
        """
        Wait for a tool execution result with deadline-based timeout.
        Uses asyncio.wait (not wait_for) so the Future is NOT cancelled on timeout,
        allowing the deadline to be extended by extend_deadline().

        Args:
            request_id: Unique ID for the tool execution request
            timeout: Maximum seconds to wait for result

        Returns:
            Tool execution result or timeout error
        """
        # Reuse a Future pre-created by register_pending_tool(), else create one now
        future = self.pending_executions.get(request_id)
        if future is None:
            future = asyncio.Future()
            self.pending_executions[request_id] = future
        self.execution_times[request_id] = datetime.now()

        # Store metadata from contextvars for later use by extend_deadline
        self._metadata[request_id] = {
            'tool_use_id': _current_tool_use_id.get(None),
            'session_id': _current_session_id.get(None)
        }

        # Set initial deadline
        self._deadlines[request_id] = time.monotonic() + timeout

        try:
            if request_id in self._unconfirmed and not future.done():
                error, waited = self._unconfirmed[request_id]
                self._remember_timed_out(request_id)
                return {
                    "status": "timeout",
                    "error": error,
                    "timeout_seconds": waited,
                    "request_id": request_id
                }

            while True:
                remaining =self._deadlines[request_id] - time.monotonic()
                if remaining <= 0:
                    logger.warning(f"Timeout waiting for tool result (request_id: {request_id})")
                    self._remember_timed_out(request_id)
                    return {
                        "status": "timeout",
                        "error": "Device did not respond within timeout period",
                        "timeout_seconds": timeout,
                        # Lets the caller attach context for a late result (attach_late_context).
                        "request_id": request_id
                    }

                # Wait for up to 1 second at a time, then re-check deadline
                # asyncio.wait does NOT cancel the Future on timeout (unlike wait_for)
                done, _ = await asyncio.wait({future}, timeout=min(remaining, 1.0))
                if done:
                    result = future.result()
                    logger.info(f"Received tool result for request {request_id}: {result}")
                    return result
                # Loop re-checks deadline (which may have been extended)

        except Exception as e:
            logger.error(f"Error waiting for tool result: {str(e)}")
            return {
                "status": "error",
                "error": f"Error waiting for tool result: {str(e)}"
            }

        finally:
            # Clean up
            self._unconfirmed.pop(request_id, None)
            self.pending_executions.pop(request_id, None)
            self.execution_times.pop(request_id, None)
            self._deadlines.pop(request_id, None)
            self._metadata.pop(request_id, None)

    def _remember_timed_out(self, request_id: str) -> None:
        now = time.monotonic()
        for stale in [r for r, info in self._timed_out.items()
                      if now - info["at"] > self.LATE_RESULT_WINDOW_SECONDS]:
            del self._timed_out[stale]
        self._timed_out[request_id] = {**self._metadata.get(request_id, {}), "at": now}

    def attach_late_context(self, request_id: str, context: Dict[str, Any]) -> None:
        """Add what the caller knows (tool name, user, conversation) to a timed-out
        request, for whoever applies its late result. No-op if it did not time out."""
        if request_id in self._timed_out:
            self._timed_out[request_id].update(context)

    def take_timed_out(self, request_id: str) -> Optional[Dict[str, Any]]:
        """Claim a timed-out request whose result has now arrived. Returns its stored
        context once, or None if the request never timed out or is too old."""
        info = self._timed_out.pop(request_id, None)
        if info is None or time.monotonic() - info["at"] > self.LATE_RESULT_WINDOW_SECONDS:
            return None
        return info

    def remember_late_result(self, tool_use_id: str, result: Dict[str, Any]) -> None:
        now = time.monotonic()
        for stale in [t for t, (_, at) in self._late_results.items()
                      if now - at > self.LATE_RESULT_WINDOW_SECONDS]:
            del self._late_results[stale]
        self._late_results[tool_use_id] = (result, now)

    def late_result(self, tool_use_id: Optional[str]) -> Optional[Dict[str, Any]]:
        """The real result of a tool call that timed out, if it has arrived since."""
        return self._late_results.get(tool_use_id, (None, 0.0))[0]

    def extend_deadline(self, request_id: str, additional_seconds: float) -> Optional[Dict[str, Optional[str]]]:
        """
        Extend the deadline for a pending tool execution.
        Called when Android sends a tool_status indicating it needs more time (e.g., waiting for unlock).

        Args:
            request_id: The request ID to extend
            additional_seconds: Number of seconds to add to the deadline

        Returns:
            The stored metadata (tool_use_id, session_id) if found, None otherwise
        """
        if request_id not in self._deadlines:
            logger.warning(f"extend_deadline: No pending deadline for request_id={request_id} (may have already completed)")
            return None

        old_deadline = self._deadlines[request_id]
        new_deadline = time.monotonic() + additional_seconds
        self._deadlines[request_id] = new_deadline

        # Also update execution_times to prevent cleanup_old_executions from reaping this
        self.execution_times[request_id] = datetime.now()

        logger.info(f"Extended deadline for {request_id} by {additional_seconds}s (was {old_deadline - time.monotonic():.1f}s remaining, now {additional_seconds:.1f}s)")

        return self._metadata.get(request_id)

    def handle_tool_result(self, request_id: str, result: Dict[str, Any]) -> bool:
        """
        Handle an incoming tool result from the Android device.

        Args:
            request_id: The request ID this result corresponds to
            result: The tool execution result

        Returns:
            True if a pending execution was found and completed, False otherwise
        """
        future = self.pending_executions.get(request_id)

        if future and not future.done():
            # Complete the future with the result
            future.set_result(result)
            logger.info(f"Completed pending execution for request {request_id}")
            return True
        else:
            if future and future.done():
                logger.warning(f"Received duplicate result for request {request_id}")
            elif request_id in self._timed_out:
                logger.warning(f"Received late result for timed-out request {request_id}")
            else:
                logger.warning(f"Received result for unknown request {request_id}")
            return False

    def cleanup_old_executions(self, max_age_seconds: int = 60):
        """
        Clean up old pending executions that were never completed.
        This prevents memory leaks from abandoned requests.

        Args:
            max_age_seconds: Maximum age for pending executions
        """
        now = datetime.now()
        cutoff_time = now - timedelta(seconds=max_age_seconds)

        to_remove = []
        for request_id, timestamp in self.execution_times.items():
            if timestamp < cutoff_time:
                to_remove.append(request_id)

        for request_id in to_remove:
            future = self.pending_executions.pop(request_id, None)
            self._unconfirmed.pop(request_id, None)
            self.execution_times.pop(request_id, None)
            self._deadlines.pop(request_id, None)
            self._metadata.pop(request_id, None)

            if future and not future.done():
                # Cancel the future with a timeout error
                future.set_exception(
                    asyncio.TimeoutError(f"Execution abandoned after {max_age_seconds} seconds")
                )
                logger.info(f"Cleaned up abandoned execution {request_id}")

    def get_pending_count(self) -> int:
        """Get the number of pending tool executions."""
        return len(self.pending_executions)

# Global instance
tool_result_handler = ToolResultHandler()
