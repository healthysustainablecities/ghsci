import { Box, CircularProgress } from '@mui/material';
import React from 'react';
import { useProjectGate } from '../../hooks/useProjectGate';
import ProjectSelector from '../../pages/ProjectSelector';
import ProjectGateErrorBoundary from '../common/ProjectGateErrorBoundary';

interface ProjectGateProps {
  children: React.ReactNode;
}

function ProjectGateContent({ children }: ProjectGateProps) {
  const { isLoading, isError, needsSetup } = useProjectGate();

  if (isLoading) {
    return (
      <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: '100vh' }}>
        <CircularProgress />
      </Box>
    );
  }

  if (isError) {
    return <ProjectSelector errorMessage="Failed to load settings. Please retry." />;
  }

  if (needsSetup) {
    return <ProjectSelector />;
  }

  return <>{children}</>;
}

export default function ProjectGate({ children }: ProjectGateProps) {
  return (
    <ProjectGateErrorBoundary>
      <ProjectGateContent>{children}</ProjectGateContent>
    </ProjectGateErrorBoundary>
  );
}
