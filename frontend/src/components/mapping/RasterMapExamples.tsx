import React from 'react';
import { Box, Typography, Paper, Stack } from '@mui/material';
import RasterMap from './RasterMap';

export default function RasterMapExamples() {
  // Example raster URLs - these would typically come from your results or data sources
  const exampleRasters = [
    {
      id: 'example1',
      name: 'Population Density',
      url: 'http://localhost:8000/api/v1/static/rasters/sample.tif',
      description: 'Example population density raster'
    },
    {
      id: 'example2', 
      name: 'Land Use',
      url: 'http://localhost:8000/api/v1/static/rasters/sample.tif',
      description: 'Example land use classification raster'
    }
  ];

  return (
    <Stack spacing={3}>
      <Typography variant="h5" gutterBottom>
        Raster Map Examples
      </Typography>
      
      <Typography variant="body1" color="text.secondary">
        These are example raster visualizations using the RasterMap component.
        In a real application, these would display actual computation results.
      </Typography>

      {exampleRasters.map((raster) => (
        <Paper key={raster.id} sx={{ p: 3 }}>
          <Stack spacing={2}>
            <Box>
              <Typography variant="h6" gutterBottom>
                {raster.name}
              </Typography>
              <Typography variant="body2" color="text.secondary">
                {raster.description}
              </Typography>
            </Box>
            
            <RasterMap
              rasterUrl={raster.url}
              height={400}
              legend={{
                mode: 'continuous',
                continuous: {
                  title: raster.name,
                  units: 'units',
                  orientation: 'horizontal',
                  dense: true
                }
              }}
            />
          </Stack>
        </Paper>
      ))}
    </Stack>
  );
}