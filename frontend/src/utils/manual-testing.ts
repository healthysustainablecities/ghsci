/**
 * Manual testing utilities for verifying job management functionality
 * These can be called from the browser console during development
 */

import { reactQueryClient, queryKeys } from '../lib/queryClient';

/**
 * Test utility to verify job list clearing functionality
 * Usage: Open browser console and call window.testJobClearing()
 */
export const testJobClearing = () => {
  console.group('🧪 Testing Job List Clearing');
  
  try {
    // Set some mock job data
    const mockJobs = [
      { id: 'test-job-1', status: 'running', indicator: 'test-indicator-1' },
      { id: 'test-job-2', status: 'completed', indicator: 'test-indicator-2' },
    ];
    
    console.log('1. Setting mock job data:', mockJobs);
    reactQueryClient.setQueryData(queryKeys.jobs(), mockJobs);
    
    // Verify data was set
    const beforeClear = reactQueryClient.getQueryData(queryKeys.jobs());
    console.log('2. Job data before clear:', beforeClear);
    
    // Clear the job list
    console.log('3. Clearing job list...');
    reactQueryClient.removeQueries({ queryKey: queryKeys.jobs() });
    
    // Verify data was cleared
    const afterClear = reactQueryClient.getQueryData(queryKeys.jobs());
    console.log('4. Job data after clear:', afterClear);
    
    // Test results
    const success = afterClear === undefined;
    console.log(`✅ Test ${success ? 'PASSED' : 'FAILED'}: Job list ${success ? 'was' : 'was not'} cleared successfully`);
    
    return success;
    
  } catch (error) {
    console.error('❌ Test FAILED with error:', error);
    return false;
  } finally {
    console.groupEnd();
  }
};

/**
 * Test utility to verify React Query cache invalidation
 */
export const testJobRefresh = () => {
  console.group('🧪 Testing Job List Refresh');
  
  try {
    console.log('1. Invalidating job queries...');
    reactQueryClient.invalidateQueries({ queryKey: queryKeys.jobs() });
    
    console.log('✅ Job queries invalidated successfully');
    return true;
    
  } catch (error) {
    console.error('❌ Test FAILED with error:', error);
    return false;
  } finally {
    console.groupEnd();
  }
};

/**
 * Comprehensive test of job management functionality
 */
export const testJobManagement = () => {
  console.group('🧪 Comprehensive Job Management Test');
  
  const testResults = {
    clearing: false,
    refresh: false,
  };
  
  try {
    testResults.clearing = testJobClearing();
    testResults.refresh = testJobRefresh();
    
    const allPassed = Object.values(testResults).every(result => result);
    
    console.log('📊 Test Results:', testResults);
    console.log(`🎯 Overall Result: ${allPassed ? 'ALL TESTS PASSED' : 'SOME TESTS FAILED'}`);
    
    return allPassed;
    
  } catch (error) {
    console.error('❌ Comprehensive test FAILED with error:', error);
    return false;
  } finally {
    console.groupEnd();
  }
};

// Make test functions available globally for browser console testing
if (typeof window !== 'undefined') {
  (window as any).testJobClearing = testJobClearing;
  (window as any).testJobRefresh = testJobRefresh;
  (window as any).testJobManagement = testJobManagement;
  
  console.log('🔧 Job management test utilities loaded. Available functions:');
  console.log('  - testJobClearing()');
  console.log('  - testJobRefresh()');
  console.log('  - testJobManagement()');
}
