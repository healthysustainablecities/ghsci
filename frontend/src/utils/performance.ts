/**
 * Performance Utilities
 *
 * Utilities for performance monitoring, optimization,
 * and bundle analysis for spatial web applications.
 */

// ============================================================================
// Performance Monitoring
// ============================================================================

export interface PerformanceMetrics {
  loadTime: number;
  renderTime: number;
  memoryUsage: number;
  bundleSize: number;
  mapRenderTime?: number;
  spatialQueryTime?: number;
}

export class PerformanceMonitor {
  private static instance: PerformanceMonitor;
  private metrics: PerformanceMetrics[] = [];
  private observers: PerformanceObserver[] = [];

  private constructor() {}

  static getInstance(): PerformanceMonitor {
    if (!PerformanceMonitor.instance) {
      PerformanceMonitor.instance = new PerformanceMonitor();
    }
    return PerformanceMonitor.instance;
  }

  /**
   * Start performance monitoring
   */
  startMonitoring(): void {
    // Monitor Core Web Vitals
    this.observeLCP();
    this.observeFID();
    this.observeCLS();
    this.observeFCP();
    this.observeTTI();
  }

  /**
   * Stop performance monitoring
   */
  stopMonitoring(): void {
    this.observers.forEach(observer => observer.disconnect());
    this.observers = [];
  }

  /**
   * Measure function execution time
   */
  measureFunction<T>(name: string, fn: () => T): T {
    const start = performance.now();
    const result = fn();
    const end = performance.now();

    this.recordMetric({
      loadTime: 0,
      renderTime: end - start,
      memoryUsage: 0,
      bundleSize: 0,
    });

    console.log(`Performance: ${name} took ${end - start}ms`);
    return result;
  }

  /**
   * Measure async function execution time
   */
  async measureAsyncFunction<T>(name: string, fn: () => Promise<T>): Promise<T> {
    const start = performance.now();
    const result = await fn();
    const end = performance.now();

    this.recordMetric({
      loadTime: 0,
      renderTime: end - start,
      memoryUsage: 0,
      bundleSize: 0,
    });

    console.log(`Performance: ${name} took ${end - start}ms`);
    return result;
  }

  /**
   * Measure map rendering performance
   */
  measureMapRender(renderFn: () => void): void {
    const start = performance.now();
    renderFn();
    const end = performance.now();

    this.recordMetric({
      loadTime: 0,
      renderTime: 0,
      memoryUsage: 0,
      bundleSize: 0,
      mapRenderTime: end - start,
    });

    console.log(`Performance: Map render took ${end - start}ms`);
  }

  /**
   * Measure spatial query performance
   */
  measureSpatialQuery<T>(queryFn: () => T): T {
    const start = performance.now();
    const result = queryFn();
    const end = performance.now();

    this.recordMetric({
      loadTime: 0,
      renderTime: 0,
      memoryUsage: 0,
      bundleSize: 0,
      spatialQueryTime: end - start,
    });

    console.log(`Performance: Spatial query took ${end - start}ms`);
    return result;
  }

  /**
   * Get performance metrics
   */
  getMetrics(): PerformanceMetrics[] {
    return [...this.metrics];
  }

  /**
   * Get average performance metrics
   */
  getAverageMetrics(): Partial<PerformanceMetrics> {
    if (this.metrics.length === 0) return {};

    const totals = this.metrics.reduce((acc, metric) => ({
      loadTime: acc.loadTime + metric.loadTime,
      renderTime: acc.renderTime + metric.renderTime,
      memoryUsage: acc.memoryUsage + metric.memoryUsage,
      bundleSize: acc.bundleSize + metric.bundleSize,
      mapRenderTime: (acc.mapRenderTime || 0) + (metric.mapRenderTime || 0),
      spatialQueryTime: (acc.spatialQueryTime || 0) + (metric.spatialQueryTime || 0),
    }), {
      loadTime: 0,
      renderTime: 0,
      memoryUsage: 0,
      bundleSize: 0,
      mapRenderTime: 0,
      spatialQueryTime: 0,
    });

    const count = this.metrics.length;
    return {
      loadTime: totals.loadTime / count,
      renderTime: totals.renderTime / count,
      memoryUsage: totals.memoryUsage / count,
      bundleSize: totals.bundleSize / count,
      mapRenderTime: totals.mapRenderTime / count,
      spatialQueryTime: totals.spatialQueryTime / count,
    };
  }

  /**
   * Record a performance metric
   */
  private recordMetric(metric: PerformanceMetrics): void {
    this.metrics.push(metric);

    // Keep only last 100 metrics
    if (this.metrics.length > 100) {
      this.metrics.shift();
    }
  }

  /**
   * Observe Largest Contentful Paint
   */
  private observeLCP(): void {
    if ('PerformanceObserver' in window) {
      const observer = new PerformanceObserver((list) => {
        const entries = list.getEntries();
        const lastEntry = entries[entries.length - 1];

        this.recordMetric({
          loadTime: lastEntry.startTime,
          renderTime: 0,
          memoryUsage: 0,
          bundleSize: 0,
        });
      });

      observer.observe({ entryTypes: ['largest-contentful-paint'] });
      this.observers.push(observer);
    }
  }

  /**
   * Observe First Input Delay
   */
  private observeFID(): void {
    if ('PerformanceObserver' in window) {
      const observer = new PerformanceObserver((list) => {
        const entries = list.getEntries();
        entries.forEach((entry) => {
          this.recordMetric({
            loadTime: 0,
            renderTime: entry.processingStart - entry.startTime,
            memoryUsage: 0,
            bundleSize: 0,
          });
        });
      });

      observer.observe({ entryTypes: ['first-input'] });
      this.observers.push(observer);
    }
  }

  /**
   * Observe Cumulative Layout Shift
   */
  private observeCLS(): void {
    if ('PerformanceObserver' in window) {
      let clsValue = 0;
      const observer = new PerformanceObserver((list) => {
        const entries = list.getEntries();
        entries.forEach((entry) => {
          if (!entry.hadRecentInput) {
            clsValue += entry.value;
          }
        });
      });

      observer.observe({ entryTypes: ['layout-shift'] });
      this.observers.push(observer);
    }
  }

  /**
   * Observe First Contentful Paint
   */
  private observeFCP(): void {
    if ('PerformanceObserver' in window) {
      const observer = new PerformanceObserver((list) => {
        const entries = list.getEntries();
        entries.forEach((entry) => {
          this.recordMetric({
            loadTime: entry.startTime,
            renderTime: 0,
            memoryUsage: 0,
            bundleSize: 0,
          });
        });
      });

      observer.observe({ entryTypes: ['paint'] });
      this.observers.push(observer);
    }
  }

  /**
   * Observe Time to Interactive
   */
  private observeTTI(): void {
    if ('PerformanceObserver' in window) {
      const observer = new PerformanceObserver((list) => {
        const entries = list.getEntries();
        entries.forEach((entry) => {
          this.recordMetric({
            loadTime: entry.startTime,
            renderTime: 0,
            memoryUsage: 0,
            bundleSize: 0,
          });
        });
      });

      observer.observe({ entryTypes: ['navigation'] });
      this.observers.push(observer);
    }
  }
}

// ============================================================================
// Bundle Analysis
// ============================================================================

export interface BundleInfo {
  name: string;
  size: number;
  gzippedSize: number;
  dependencies: string[];
  isSpatial: boolean;
}

export class BundleAnalyzer {
  private static instance: BundleAnalyzer;
  private bundles: BundleInfo[] = [];

  private constructor() {}

  static getInstance(): BundleAnalyzer {
    if (!BundleAnalyzer.instance) {
      BundleAnalyzer.instance = new BundleAnalyzer();
    }
    return BundleAnalyzer.instance;
  }

  /**
   * Analyze bundle size
   */
  analyzeBundle(): BundleInfo[] {
    // This would typically be done at build time
    // For now, we'll return mock data
    return [
      {
        name: 'main',
        size: 1024 * 1024, // 1MB
        gzippedSize: 256 * 1024, // 256KB
        dependencies: ['react', 'react-dom', 'maplibre-gl'],
        isSpatial: true,
      },
      {
        name: 'vendor',
        size: 2 * 1024 * 1024, // 2MB
        gzippedSize: 512 * 1024, // 512KB
        dependencies: ['@mui/material', '@tanstack/react-query'],
        isSpatial: false,
      },
    ];
  }

  /**
   * Get spatial bundle size
   */
  getSpatialBundleSize(): number {
    return this.bundles
      .filter(bundle => bundle.isSpatial)
      .reduce((total, bundle) => total + bundle.size, 0);
  }

  /**
   * Get total bundle size
   */
  getTotalBundleSize(): number {
    return this.bundles.reduce((total, bundle) => total + bundle.size, 0);
  }

  /**
   * Get bundle size recommendations
   */
  getRecommendations(): string[] {
    const recommendations: string[] = [];
    const totalSize = this.getTotalBundleSize();
    const spatialSize = this.getSpatialBundleSize();

    if (totalSize > 5 * 1024 * 1024) { // 5MB
      recommendations.push('Consider code splitting to reduce initial bundle size');
    }

    if (spatialSize > 2 * 1024 * 1024) { // 2MB
      recommendations.push('Consider lazy loading spatial components');
    }

    if (this.bundles.some(bundle => bundle.gzippedSize / bundle.size > 0.7)) {
      recommendations.push('Enable gzip compression for better performance');
    }

    return recommendations;
  }
}

// ============================================================================
// Memory Management
// ============================================================================

export class MemoryManager {
  private static instance: MemoryManager;
  private memoryUsage: number[] = [];

  private constructor() {}

  static getInstance(): MemoryManager {
    if (!MemoryManager.instance) {
      MemoryManager.instance = new MemoryManager();
    }
    return MemoryManager.instance;
  }

  /**
   * Get current memory usage
   */
  getMemoryUsage(): number {
    if ('memory' in performance) {
      const { memory } = (performance as any);
      return memory.usedJSHeapSize;
    }
    return 0;
  }

  /**
   * Monitor memory usage
   */
  startMonitoring(): void {
    setInterval(() => {
      const usage = this.getMemoryUsage();
      this.memoryUsage.push(usage);

      // Keep only last 100 measurements
      if (this.memoryUsage.length > 100) {
        this.memoryUsage.shift();
      }
    }, 1000);
  }

  /**
   * Get memory usage history
   */
  getMemoryHistory(): number[] {
    return [...this.memoryUsage];
  }

  /**
   * Check for memory leaks
   */
  checkForMemoryLeaks(): boolean {
    if (this.memoryUsage.length < 10) return false;

    const recent = this.memoryUsage.slice(-10);
    const older = this.memoryUsage.slice(-20, -10);

    const recentAvg = recent.reduce((a, b) => a + b, 0) / recent.length;
    const olderAvg = older.reduce((a, b) => a + b, 0) / older.length;

    // If memory usage has increased by more than 50% in recent measurements
    return recentAvg > olderAvg * 1.5;
  }

  /**
   * Force garbage collection (if available)
   */
  forceGC(): void {
    if ('gc' in window) {
      (window as any).gc();
    }
  }
}

// ============================================================================
// Spatial Performance Optimization
// ============================================================================

export class SpatialPerformanceOptimizer {
  private static instance: SpatialPerformanceOptimizer;
  private tileCache: Map<string, any> = new Map();
  private maxCacheSize = 1000;

  private constructor() {}

  static getInstance(): SpatialPerformanceOptimizer {
    if (!SpatialPerformanceOptimizer.instance) {
      SpatialPerformanceOptimizer.instance = new SpatialPerformanceOptimizer();
    }
    return SpatialPerformanceOptimizer.instance;
  }

  /**
   * Cache spatial data
   */
  cacheSpatialData(key: string, data: any): void {
    if (this.tileCache.size >= this.maxCacheSize) {
      // Remove oldest entry
      const firstKey = this.tileCache.keys().next().value;
      this.tileCache.delete(firstKey);
    }

    this.tileCache.set(key, data);
  }

  /**
   * Get cached spatial data
   */
  getCachedSpatialData(key: string): any {
    return this.tileCache.get(key);
  }

  /**
   * Clear spatial cache
   */
  clearSpatialCache(): void {
    this.tileCache.clear();
  }

  /**
   * Optimize map rendering
   */
  optimizeMapRendering(map: any): void {
    // Disable unnecessary features for better performance
    map.setRenderWorldCopies(false);
    map.setMaxZoom(18);
    map.setMinZoom(0);

    // Optimize for performance
    map.setMaxBounds(null);
    map.setPitch(0);
    map.setBearing(0);
  }

  /**
   * Optimize spatial queries
   */
  optimizeSpatialQuery(query: any): any {
    // Add spatial index if not present
    if (!query.spatialIndex) {
      query.spatialIndex = true;
    }

    // Limit result count
    if (!query.limit) {
      query.limit = 1000;
    }

    return query;
  }
}

// ============================================================================
// Performance Utilities
// ============================================================================

/**
 * Debounce function for performance optimization
 */
export function debounce<T extends(...args: any[]) => any>(
  func: T,
  wait: number
): (...args: Parameters<T>) => void {
  let timeout: NodeJS.Timeout;

  return (...args: Parameters<T>) => {
    clearTimeout(timeout);
    timeout = setTimeout(() => func(...args), wait);
  };
}

/**
 * Throttle function for performance optimization
 */
export function throttle<T extends(...args: any[]) => any>(
  func: T,
  limit: number
): (...args: Parameters<T>) => void {
  let inThrottle: boolean;

  return (...args: Parameters<T>) => {
    if (!inThrottle) {
      func(...args);
      inThrottle = true;
      setTimeout(() => inThrottle = false, limit);
    }
  };
}

/**
 * Lazy load component
 */
export function lazyLoad<T extends React.ComponentType<any>>(
  importFn: () => Promise<{ default: T }>
): React.LazyExoticComponent<T> {
  return React.lazy(importFn);
}

/**
 * Check if device is low-end
 */
export function isLowEndDevice(): boolean {
  const { connection } = (navigator as any);
  if (connection) {
    return connection.effectiveType === 'slow-2g' || connection.effectiveType === '2g';
  }

  const { memory } = (performance as any);
  if (memory) {
    return memory.jsHeapSizeLimit < 100 * 1024 * 1024; // 100MB
  }

  return false;
}

/**
 * Get performance recommendations
 */
export function getPerformanceRecommendations(): string[] {
  const recommendations: string[] = [];

  if (isLowEndDevice()) {
    recommendations.push('Consider reducing map complexity for low-end devices');
    recommendations.push('Enable aggressive caching for spatial data');
    recommendations.push('Use lower resolution tiles');
  }

  const memoryManager = MemoryManager.getInstance();
  if (memoryManager.checkForMemoryLeaks()) {
    recommendations.push('Memory leak detected - check for proper cleanup');
  }

  return recommendations;
}

// ============================================================================
// Global Performance Monitor
// ============================================================================

export const performanceMonitor = PerformanceMonitor.getInstance();
export const bundleAnalyzer = BundleAnalyzer.getInstance();
export const memoryManager = MemoryManager.getInstance();
export const spatialOptimizer = SpatialPerformanceOptimizer.getInstance();
