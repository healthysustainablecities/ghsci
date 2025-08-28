import React, { useState } from 'react';
import { 
  Box, 
  Typography, 
  Paper, 
  Stack, 
  TextField, 
  FormControl, 
  InputLabel, 
  Select, 
  MenuItem,
  Button,
  Divider
} from '@mui/material';
import { ResultsMap } from '../components/results';

export default function ResultsMapDemo() {
  const [selectedRegion, setSelectedRegion] = useState<string>('');
  const [mapHeight, setMapHeight] = useState<number>(600);

  const predefinedRegions = [
    { value: 'default', label: 'Default (All Results)' },
    { value: 'Turin', label: 'Turin' },
    { value: 'Moncalieri', label: 'Moncalieri' }
  ];

  return (
    <Box sx={{ p: 3, height: '100vh', display: 'flex', flexDirection: 'column' }}>
      <Stack spacing={3}>
        {/* Header */}
        <Box>
          <Typography variant="h4" gutterBottom>
            Results Map Demo
          </Typography>
          <Typography variant="body1" color="text.secondary">
            Interactive map displaying computed indicator results with layer controls
          </Typography>
        </Box>

        {/* Controls */}
        <Paper sx={{ p: 3 }}>
          <Stack direction="row" spacing={3} alignItems="center">
            <FormControl sx={{ minWidth: 200 }}>
              <InputLabel>Region Filter</InputLabel>
              <Select
                value={selectedRegion}
                label="Region Filter"
                onChange={(e) => setSelectedRegion(e.target.value)}
              >
                {predefinedRegions.map((region) => (
                  <MenuItem key={region.value} value={region.value}>
                    {region.label}
                  </MenuItem>
                ))}
              </Select>
            </FormControl>

            <TextField
              label="Map Height (px)"
              type="number"
              value={mapHeight}
              onChange={(e) => setMapHeight(Number(e.target.value))}
              inputProps={{ min: 300, max: 1200, step: 50 }}
              sx={{ width: 150 }}
            />

            <Button 
              variant="outlined" 
              onClick={() => setSelectedRegion('')}
              disabled={!selectedRegion}
            >
              Clear Filter
            </Button>
          </Stack>
        </Paper>

        <Divider />

        {/* Map Component */}
        <Box sx={{ flexGrow: 1, minHeight: 0 }}>
          <ResultsMap
            region={selectedRegion || undefined}
            height={mapHeight}
          />
        </Box>
      </Stack>
    </Box>
  );
}
