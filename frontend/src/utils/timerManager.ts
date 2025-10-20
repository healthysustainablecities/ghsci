/**
 * Timer Management Utility
 *
 * Centralized timer management to replace complex timer handling
 * in SSEClient and other components.
 */

import { useEffect } from 'react';

export interface TimerConfig {
  delay: number;
  maxDelay?: number;
  backoffMultiplier?: number;
  maxAttempts?: number;
  onTimeout?: () => void;
  onTick?: (attempt: number) => void;
}

export class TimerManager {
  private timers = new Map<string, NodeJS.Timeout>();
  private intervals = new Map<string, NodeJS.Timeout>();
  private timeouts = new Map<string, NodeJS.Timeout>();

  /**
   * Set a timeout that can be cancelled
   */
  setTimeout(id: string, callback: () => void, delay: number): void {
    this.clearTimeout(id);
    const timer = setTimeout(() => {
      this.timers.delete(id);
      callback();
    }, delay);
    this.timers.set(id, timer);
  }

  /**
   * Set an interval that can be cancelled
   */
  setInterval(id: string, callback: () => void, delay: number): void {
    this.clearInterval(id);
    const timer = setInterval(callback, delay);
    this.intervals.set(id, timer);
  }

  /**
   * Set a timeout with exponential backoff
   */
  setTimeoutWithBackoff(
    id: string,
    callback: () => void,
    config: TimerConfig
  ): void {
    this.clearTimeout(id);

    const {
      delay,
      maxDelay = delay * 10,
      backoffMultiplier = 2,
      maxAttempts = 10,
      onTimeout,
      onTick,
    } = config;

    let attempt = 0;
    let currentDelay = delay;

    const execute = () => {
      attempt++;
      onTick?.(attempt);

      if (attempt >= maxAttempts) {
        onTimeout?.();
        return;
      }

      const timer = setTimeout(() => {
        this.timers.delete(id);
        callback();
      }, currentDelay);

      this.timers.set(id, timer);
      currentDelay = Math.min(currentDelay * backoffMultiplier, maxDelay);
    };

    execute();
  }

  /**
   * Clear a specific timeout
   */
  clearTimeout(id: string): void {
    const timer = this.timers.get(id);
    if (timer) {
      clearTimeout(timer);
      this.timers.delete(id);
    }
  }

  /**
   * Clear a specific interval
   */
  clearInterval(id: string): void {
    const timer = this.intervals.get(id);
    if (timer) {
      clearInterval(timer);
      this.intervals.delete(id);
    }
  }

  /**
   * Clear all timers
   */
  clearAll(): void {
    // Clear timeouts
    for (const timer of this.timers.values()) {
      clearTimeout(timer);
    }
    this.timers.clear();

    // Clear intervals
    for (const timer of this.intervals.values()) {
      clearInterval(timer);
    }
    this.intervals.clear();

    // Clear timeouts map
    for (const timer of this.timeouts.values()) {
      clearTimeout(timer);
    }
    this.timeouts.clear();
  }

  /**
   * Check if a timer is active
   */
  hasTimer(id: string): boolean {
    return this.timers.has(id) || this.intervals.has(id) || this.timeouts.has(id);
  }

  /**
   * Get all active timer IDs
   */
  getActiveTimers(): string[] {
    return [
      ...Array.from(this.timers.keys()),
      ...Array.from(this.intervals.keys()),
      ...Array.from(this.timeouts.keys()),
    ];
  }

  /**
   * Cleanup method for component unmount
   */
  destroy(): void {
    this.clearAll();
  }
}

/**
 * Global timer manager instance
 */
export const timerManager = new TimerManager();

/**
 * Hook for using timer manager in React components
 */
export function useTimerManager() {
  return timerManager;
}

/**
 * Hook that automatically cleans up timers on unmount
 */
export function useTimerManagerWithCleanup() {
  const manager = timerManager;

  // Cleanup on unmount
  useEffect(() => {
    return () => {
      manager.clearAll();
    };
  }, [manager]);

  return manager;
}
