/**
 * Usage examples for the Nominatim service
 * 
 * These examples show how to use the extracted Nominatim logic
 * outside of React components in various scenarios.
 */

import { 
  searchPlacesWithFallback, 
  searchPlacesSimple, 
  findBestPlace,
  toGeoJsonFeature 
} from './index';

/**
 * Example 1: Search for places with full fallback support
 */
export async function exampleSearchWithFallback() {
  const result = await searchPlacesWithFallback('Firenze');
  
  console.log(`Found ${result.places.length} places`);
  console.log(`Used fallback: ${result.usedFallback}`);
  console.log(`Errors: ${result.errors.join(', ')}`);
  
  // Process results
  for (const place of result.places) {
    console.log(`- ${place.displayName} (${place.localName})`);
    console.log(`  English: ${place.englishName}`);
    console.log(`  Has polygon: ${place.hasPolygon}`);
    console.log(`  OSM ID: ${place.osmId}`);
  }
  
  return result.places;
}

/**
 * Example 2: Find the best single match for a place
 */
export async function exampleFindBestPlace() {
  const place = await findBestPlace('Turin, Italy');
  
  if (place) {
    console.log(`Best match: ${place.displayName}`);
    console.log(`Local name: ${place.localName}`);
    console.log(`English name: ${place.englishName}`);
    
    // Convert to GeoJSON for map rendering
    const feature = toGeoJsonFeature(place);
    console.log('GeoJSON geometry type:', feature.geometry.type);
    
    return feature;
  } else {
    console.log('No place found');
    return null;
  }
}

/**
 * Example 3: Simple search without fallbacks (faster, less comprehensive)
 */
export async function exampleSimpleSearch() {
  const result = await searchPlacesSimple('Milan', {
    limit: 5,
    acceptLanguage: 'it,en'
  });
  
  return result.places.map(place => ({
    name: place.displayName,
    localName: place.localName,
    englishName: place.englishName
  }));
}

/**
 * Example 4: Batch search for multiple places
 */
export async function exampleBatchSearch(queries: string[]) {
  const results = await Promise.all(
    queries.map(query => findBestPlace(query))
  );
  
  const places = results.filter(place => place !== null);
  
  console.log(`Successfully found ${places.length} out of ${queries.length} places`);
  
  return places.map(place => ({
    displayName: place.displayName,
    feature: toGeoJsonFeature(place)
  }));
}

/**
 * Example 5: Use in a Node.js script or non-React context
 */
export async function exampleNodejsUsage() {
  try {
    // This can be called from any JavaScript environment
    const place = await findBestPlace('Barcelona');
    
    if (place) {
      // Save to file, send to API, etc.
      const geoJsonFeature = toGeoJsonFeature(place);
      
      console.log('Place found, ready for processing:');
      console.log(JSON.stringify(geoJsonFeature, null, 2));
      
      return geoJsonFeature;
    }
  } catch (error) {
    console.error('Search failed:', error);
    return null;
  }
}
