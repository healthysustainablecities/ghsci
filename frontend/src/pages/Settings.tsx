import React from 'react';
import { Box, Typography, Alert, CircularProgress, Button, TextField, Chip, Paper, Divider } from '@mui/material';
import { FolderOpen as FolderOpenIcon } from '@mui/icons-material';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import Form from '@rjsf/mui';
import validator from '@rjsf/validator-ajv8';
import { useGetSettingsApiV1SettingsGet } from '../generated/api';
import { useCommonToasts } from '../hooks/useCommonToasts';

// Custom widget for directory path selection with relative path display
const DirectoryPathWidget: React.FC<{
  value?: string;
  onChange: (value: string) => void;
  label?: string;
  disabled?: boolean;
}> = (props) => {
  const toasts = useCommonToasts();
  const [selectedPath, setSelectedPath] = React.useState<string>(props.value || '');
  const [pathStructure, setPathStructure] = React.useState<string[]>([]);

  const handleBrowse = () => {
    const input = document.createElement('input');
    input.type = 'file';
    input.webkitdirectory = true;
    input.style.display = 'none';
    
    input.onchange = (e) => {
      const target = e.target as HTMLInputElement;
      if (target.files && target.files.length > 0) {
        toasts.showInfo(`Analyzing directory structure with ${target.files.length} files...`);
        
        // Analyze the directory structure
        const structure = new Set<string>();
        let rootDir = '';
        
        for (let i = 0; i < target.files.length; i++) {
          const file = target.files[i];
          if (file.webkitRelativePath) {
            const pathParts = file.webkitRelativePath.split('/');
            const rootDirectory = pathParts[0];
            
            // Store the root directory
            if (!rootDir) {
              rootDir = rootDirectory;
            }
            
            // Build the full directory structure
            let currentPath = '';
            for (let j = 0; j < pathParts.length - 1; j++) {
              currentPath = currentPath ? `${currentPath}/${pathParts[j]}` : pathParts[j];
              structure.add(currentPath);
            }
            
            // File analysis in progress
          }
        }
        
        // Get the root directory and structure
        const firstFile = target.files[0];
        if (firstFile.webkitRelativePath) {
          const pathParts = firstFile.webkitRelativePath.split('/');
          const rootDirectory = pathParts[0];
          
          // Extract all directory levels
          const directories = [];
          for (let i = 0; i < pathParts.length - 1; i++) {
            directories.push(pathParts.slice(0, i + 1).join('/'));
          }
          
          toasts.showSuccess(`Directory selected: ${rootDirectory}`);
          
          // Update the widget
          setSelectedPath(rootDirectory);
          setPathStructure(directories);
          props.onChange(rootDirectory);
        }
      }
    };
    
    input.oncancel = () => {
      toasts.showInfo('Directory selection cancelled');
    };
    
    input.click();
  };

  return (
    <Box sx={{ width: '100%' }}>
      {/* Main input field */}
      <Box sx={{ position: 'relative', mb: 1 }}>
        <TextField
          fullWidth
          value={selectedPath}
          onChange={(e) => {
            setSelectedPath(e.target.value);
            props.onChange(e.target.value);
          }}
          label={props.label}
          placeholder="Enter directory path or browse to select"
          disabled={props.disabled}
          size="small"
          sx={{
            '& .MuiOutlinedInput-root': {
              paddingRight: '48px',
            }
          }}
        />
        <Button
          variant="text"
          onClick={handleBrowse}
          disabled={props.disabled}
          startIcon={<FolderOpenIcon />}
          size="small"
          sx={{
            position: 'absolute',
            right: '4px',
            top: '50%',
            transform: 'translateY(-50%)',
            minWidth: 'auto',
            padding: '6px 8px',
            borderRadius: '4px',
            color: 'text.secondary',
            '&:hover': {
              backgroundColor: 'action.hover',
              color: 'text.primary',
            },
            '&:disabled': {
              color: 'action.disabled',
            }
          }}
        >
          Browse
        </Button>
      </Box>
      
      {/* Directory structure display */}
      {pathStructure.length > 0 && (
        <Box sx={{ mt: 1 }}>
          <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 1 }}>
            Directory structure:
          </Typography>
          <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 0.5 }}>
            {pathStructure.map((path, index) => (
              <Chip
                key={index}
                label={path}
                size="small"
                variant="outlined"
                color={index === 0 ? "primary" : "default"}
                sx={{ 
                  fontSize: '0.75rem',
                  '& .MuiChip-label': { px: 1 }
                }}
              />
            ))}
          </Box>
        </Box>
      )}
    </Box>
  );
};

// Server info type definition
interface ServerInfo {
  project_root: string;
  data_dir: string;
  output_dir: string;
  working_dir: string;
  db_dir: string;
  migrations_dir: string;
  config_source: string;
  environment_variables: Record<string, string | null>;
}

const Settings: React.FC = () => {
  const queryClient = useQueryClient();

  const { data: schemaResponse, isLoading: schemaLoading, error: schemaError } = useGetSettingsApiV1SettingsGet();
  
  const { data: currentSettings, isLoading: settingsLoading } = useGetSettingsApiV1SettingsGet();

  // NEW: Server info query
  const { data: serverInfo } = useQuery<ServerInfo>({
    queryKey: ['settings', 'server-info'],
    queryFn: () => fetch('/api/v1/settings/server-info').then(res => res.json()),
    refetchInterval: 30000, // Refresh every 30 seconds
  });

  // Note: Settings update not yet implemented in backend
  // const saveSettingsMutation = useUpdateSettingsApiV1SettingsPut();

  if (schemaLoading || settingsLoading) {
    return (
      <Box sx={{ display: 'flex', justifyContent: 'center', alignItems: 'center', minHeight: '400px' }}>
        <CircularProgress />
      </Box>
    );
  }

  if (schemaError) {
    return (
      <Box>
        <Typography variant="h4" component="h1" gutterBottom>
          Application Settings
        </Typography>
        <Alert severity="error">
          Failed to load settings schema: {schemaError.message}
        </Alert>
      </Box>
    );
  }

  if (!schemaResponse || !currentSettings) {
    return (
      <Box>
        <Typography variant="h4" component="h1" gutterBottom>
          Application Settings
        </Typography>
        <Alert severity="warning">
          No schema or settings data found.
        </Alert>
      </Box>
    );
  }

  const schema = schemaResponse?.jsonSchema;

  if (!schema) {
    return (
      <Box>
        <Typography variant="h4" component="h1" gutterBottom>
          Application Settings
        </Typography>
        <Alert severity="error">
          Invalid schema format.
        </Alert>
      </Box>
    );
  }

  return (
    <Box>
      <Typography variant="h4" component="h1" gutterBottom>
        Application Settings
      </Typography>
      
      {/* NEW: Server Configuration Info */}
      {serverInfo && (
        <Paper sx={{ p: 3, mb: 3, backgroundColor: 'background.paper' }}>
          <Typography variant="h6" gutterBottom>
            Server Configuration
          </Typography>
          <Divider sx={{ mb: 2 }} />
          
          <Box sx={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: 2 }}>
            <Box>
              <Typography variant="subtitle2" color="text.secondary" gutterBottom>
                Project Root
              </Typography>
              <Typography variant="body2" sx={{ fontFamily: 'monospace', backgroundColor: 'action.hover', p: 1, borderRadius: 1 }}>
                {serverInfo.project_root}
              </Typography>
            </Box>
            
            <Box>
              <Typography variant="subtitle2" color="text.secondary" gutterBottom>
                Data Directory
              </Typography>
              <Typography variant="body2" sx={{ fontFamily: 'monospace', backgroundColor: 'action.hover', p: 1, borderRadius: 1 }}>
                {serverInfo.data_dir}
              </Typography>
            </Box>
            
            <Box>
              <Typography variant="subtitle2" color="text.secondary" gutterBottom>
                Output Directory
              </Typography>
              <Typography variant="body2" sx={{ fontFamily: 'monospace', backgroundColor: 'action.hover', p: 1, borderRadius: 1 }}>
                {serverInfo.output_dir}
              </Typography>
            </Box>
            
            <Box>
              <Typography variant="subtitle2" color="text.secondary" gutterBottom>
                Working Directory
              </Typography>
              <Typography variant="body2" sx={{ fontFamily: 'monospace', backgroundColor: 'action.hover', p: 1, borderRadius: 1 }}>
                {serverInfo.working_dir}
              </Typography>
            </Box>
            
            <Box>
              <Typography variant="subtitle2" color="text.secondary" gutterBottom>
                Database Directory
              </Typography>
              <Typography variant="body2" sx={{ fontFamily: 'monospace', backgroundColor: 'action.hover', p: 1, borderRadius: 1 }}>
                {serverInfo.db_dir}
              </Typography>
            </Box>
            
            <Box>
              <Typography variant="subtitle2" color="text.secondary" gutterBottom>
                Configuration Source
              </Typography>
              <Chip 
                label={serverInfo.config_source === 'environment' ? 'Environment Variables' : 'Default'} 
                color={serverInfo.config_source === 'environment' ? 'success' : 'default'}
                size="small"
              />
            </Box>
          </Box>
          
          {serverInfo.config_source === 'environment' && (
            <Box sx={{ mt: 2 }}>
              <Typography variant="subtitle2" color="text.secondary" gutterBottom>
                Environment Variables Set:
              </Typography>
              <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 1 }}>
                {Object.entries(serverInfo.environment_variables)
                  .filter(([, value]) => value)
                  .map(([key, value]) => (
                    <Chip 
                      key={key}
                      label={`${key}=${value}`}
                      variant="outlined"
                      size="small"
                      sx={{ fontFamily: 'monospace', fontSize: '0.75rem' }}
                    />
                  ))}
              </Box>
            </Box>
          )}
        </Paper>
      )}
      
      <Alert severity="info" sx={{ mb: 3 }}>
        Settings are currently read-only. Update functionality will be available when the backend PUT endpoint is implemented.
      </Alert>

      <Form
        schema={schema}
        formData={currentSettings}
        validator={validator}
        widgets={{
          DirectoryPath: DirectoryPathWidget
        }}
        disabled={true}
        showErrorList={false}
        noHtml5Validate
        uiSchema={{
          "ui:submitButtonOptions": {
            submitText: "Settings (Read-Only)"
          },
        }}
      />
    </Box>
  );
};

export default Settings;
