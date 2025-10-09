import { Box, Button, Card, CardContent, Stack, TextField, Typography } from '@mui/material';
import { useState } from 'react';
import { useNewProject, validateProjectName } from '../../hooks/useNewProject';

export interface NewProjectFormProps {
  autoFocus?: boolean;
  onCreated?: (name: string) => void;
  variant?: 'page' | 'modal';
}

export default function NewProjectForm({ autoFocus, onCreated, variant = 'page' }: NewProjectFormProps) {
  const [name, setName] = useState('');
  const { creating, createAndOpen } = useNewProject();

  const errorText = validateProjectName(name);
  const isValid = !errorText && name.trim().length > 0;

  const handleSubmit = async () => {
    const maybeError = await createAndOpen(name);
    if (!maybeError) {
      const created = name.trim();
      setName('');
      onCreated?.(created);
    }
  };

  const content = (
    <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2} alignItems={{ xs: 'stretch', sm: 'center' }}>
      <TextField
        autoFocus={autoFocus}
        label="New project name"
        value={name}
        onChange={(e) => setName(e.target.value)}
        error={false}
        helperText={errorText || 'Use lowercase letters, numbers, and hyphens only'}
        slotProps={{ formHelperText: { sx: { color: 'text.secondary' } } }}
        fullWidth
        placeholder="e.g., my-project"
        disabled={creating}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && isValid) {
            handleSubmit();
          }
        }}
      />
      <Button
        variant="contained"
        onClick={handleSubmit}
        disabled={creating || !isValid}
        sx={{ minWidth: { sm: '140px' } }}
      >
        {creating ? 'Creating...' : 'Create project'}
      </Button>
    </Stack>
  );

  if (variant === 'modal') {
    return (
      <Stack spacing={3} sx={{ mt: 1 }}>
        {content}
        <Box sx={{ bgcolor: 'action.hover', p: 2, borderRadius: 1 }}>
          <Typography variant="caption" color="text.secondary" display="block" gutterBottom>
            Project Location:
          </Typography>
          <Typography variant="body2" sx={{ fontFamily: 'monospace' }}>
            {`projects/${name || '[project-name]'}/`}
          </Typography>
        </Box>
      </Stack>
    );
  }

  return (
    <Card sx={{ width: '100%' }}>
      <CardContent>
        {content}
      </CardContent>
    </Card>
  );
}
