import { Box, CircularProgress, Typography } from '@mui/material';

interface LoadingStateProps {
  message: string;
}

export default function LoadingState({ message }: LoadingStateProps) {
  return (
    <Box sx={{ p: 2, textAlign: 'center' }}>
      <CircularProgress size={24} />
      <Typography variant="body2" sx={{ mt: 1 }}>
        {message}
      </Typography>
    </Box>
  );
}
