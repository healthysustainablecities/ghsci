import {
    listProjectFilesApiV1ProjectsProjectNameFilesGet,
    uploadProjectFileApiV1ProjectsProjectNameFilesUploadPost
} from '@/generated/api';
import { CloudUpload } from '@mui/icons-material';
import {
    Box,
    Button,
    CircularProgress,
    Dialog,
    DialogActions,
    DialogContent,
    DialogTitle,
    FormHelperText,
    LinearProgress,
    List,
    ListItem,
    ListItemButton,
    ListItemText,
    Stack,
    TextField,
    Typography,
} from '@mui/material';
import { useCallback, useState } from 'react';
import { useDropzone } from 'react-dropzone';

interface FileUploadInputProps {
  value: string;
  onChange: (path: string) => void;
  kind: 'region' | 'osm' | 'pois' | 'population';
  accept: string;
  label: string;
  projectName: string;
  helperText?: string;
  disabled?: boolean;
}

interface FileItem {
  path: string;
}

interface UploadResponse {
  path: string;
  size: number;
  filename: string;
}

interface FileListResponse {
  files: FileItem[];
}


export default function FileUploadInput({
  value,
  onChange,
  kind,
  accept,
  label,
  projectName,
  helperText,
  disabled = false,
}: FileUploadInputProps) {
  const [uploading, setUploading] = useState(false);
  const [uploadProgress, setUploadProgress] = useState(0);
  const [browseOpen, setBrowseOpen] = useState(false);
  const [fileList, setFileList] = useState<FileItem[]>([]);
  const [loadingFiles, setLoadingFiles] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Load existing files for browsing
  const loadFiles = useCallback(async () => {
    if (!projectName) return;

    setLoadingFiles(true);
    setError(null);
    try {
      const response = await listProjectFilesApiV1ProjectsProjectNameFilesGet(projectName, { kind });
      setFileList((response as FileListResponse).files || []);
    } catch (err) {
      setError(`Failed to load files: ${err instanceof Error ? err.message : 'Unknown error'}`);
      setFileList([]);
    } finally {
      setLoadingFiles(false);
    }
  }, [projectName, kind]);

  // Handle file upload
  const onDrop = useCallback(async (acceptedFiles: File[]) => {
    if (!projectName || acceptedFiles.length === 0) return;

    const file = acceptedFiles[0];
    setUploading(true);
    setUploadProgress(0);
    setError(null);

    try {
      // Simulate progress for better UX
      const progressInterval = setInterval(() => {
        setUploadProgress(prev => Math.min(prev + 10, 90));
      }, 100);

      const result = await uploadProjectFileApiV1ProjectsProjectNameFilesUploadPost(
        projectName,
        {
          kind,
          file,
          filename: file.name
        }
      );

      clearInterval(progressInterval);
      setUploadProgress(100);

      // Update the form value with the returned path
      onChange((result as UploadResponse).path);

      // Close browse dialog if open
      setBrowseOpen(false);
    } catch (err) {
      setError(`Upload failed: ${err instanceof Error ? err.message : 'Unknown error'}`);
    } finally {
      setUploading(false);
      setUploadProgress(0);
    }
  }, [projectName, kind, onChange]);

  // Convert file extensions to MIME types for react-dropzone
  const getMimeTypes = (extensions: string) => {
    const mimeMap: Record<string, string[]> = {
      '.geojson': ['application/geo+json', 'application/json'],
      '.gpkg': ['application/geopackage+sqlite3'],
      '.parquet': ['application/parquet'],
      '.json': ['application/json'],
      '.pbf': ['application/octet-stream'],
      '.osm.pbf': ['application/octet-stream'],
      '.csv': ['text/csv', 'application/csv'],
      '.tif': ['image/tiff'],
      '.tiff': ['image/tiff'],
    };

    return extensions.split(',').reduce((acc, ext) => {
      const cleanExt = ext.trim();
      const mimeTypes = mimeMap[cleanExt] || ['application/octet-stream'];
      mimeTypes.forEach(mime => {
        acc[mime] = [];
      });
      return acc;
    }, {} as Record<string, string[]>);
  };

  const { getRootProps, getInputProps, isDragActive } = useDropzone({
    onDrop,
    accept: getMimeTypes(accept),
    multiple: false,
    disabled: disabled || uploading,
  });

  // Handle browse dialog
  const handleBrowseOpen = () => {
    setBrowseOpen(true);
    loadFiles();
  };

  const handleBrowseClose = () => {
    setBrowseOpen(false);
    setFileList([]);
    setError(null);
  };

  const handleFileSelect = (filePath: string) => {
    onChange(filePath);
    setBrowseOpen(false);
  };

  return (
    <Stack spacing={1}>
      {/* Current file display */}
      {value && (
        <TextField
          fullWidth
          label={label}
          value={value}
          InputProps={{ readOnly: true }}
          helperText={helperText}
          disabled={disabled}
        />
      )}

      {/* Upload area */}
      <Box
        {...getRootProps()}
        sx={{
          border: '2px dashed',
          borderColor: isDragActive ? 'primary.main' : 'grey.300',
          borderRadius: 1,
          p: 2,
          textAlign: 'center',
          cursor: disabled || uploading ? 'not-allowed' : 'pointer',
          opacity: disabled || uploading ? 0.6 : 1,
          bgcolor: isDragActive ? 'action.hover' : 'background.paper',
          transition: 'all 0.2s ease-in-out',
        }}
      >
        <input {...getInputProps()} />
        {uploading ? (
          <Stack spacing={1} alignItems="center">
            <CircularProgress size={24} />
            <Typography variant="body2">Uploading...</Typography>
            <LinearProgress
              variant="determinate"
              value={uploadProgress}
              sx={{ width: '100%' }}
            />
          </Stack>
        ) : (
          <Stack spacing={1} alignItems="center">
            <CloudUpload color="primary" />
            <Typography variant="body2">
              {isDragActive
                ? 'Drop the file here...'
                : 'Drag & drop a file here, or click to select'
              }
            </Typography>
            <Typography variant="caption" color="text.secondary">
              Accepted formats: {accept}
            </Typography>
          </Stack>
        )}
      </Box>

      {/* Action buttons */}


      {/* <Stack direction="row" spacing={1}>
        <Button
          variant="outlined"
          startIcon={<FolderOpen />}
          onClick={handleBrowseOpen}
          disabled={disabled || uploading || !projectName}
          size="small"
        >
          Browse Server Files
        </Button>
      </Stack> */}

      {/* Error display */}
      {error && (
        <FormHelperText error>
          {error}
        </FormHelperText>
      )}

      {/* Browse dialog */}
      <Dialog
        open={browseOpen}
        onClose={handleBrowseClose}
        maxWidth="sm"
        fullWidth
        disableEscapeKeyDown={false}
        aria-labelledby="file-dialog-title"
        aria-describedby="file-dialog-description"
        keepMounted={false}
        disablePortal={false}
      >
        <DialogTitle id="file-dialog-title">Select {label}</DialogTitle>
        <DialogContent id="file-dialog-description">
          {loadingFiles ? (
            <Box display="flex" justifyContent="center" p={2}>
              <CircularProgress />
            </Box>
          ) : fileList.length === 0 ? (
            <Typography color="text.secondary" textAlign="center" p={2}>
              No files found. Upload a file first.
            </Typography>
          ) : (
            <List>
              {fileList.map((file) => (
                <ListItem key={file.path} disablePadding>
                  <ListItemButton onClick={() => handleFileSelect(file.path)}>
                    <ListItemText
                      primary={file.path.split('/').pop()}
                      secondary={file.path}
                    />
                  </ListItemButton>
                </ListItem>
              ))}
            </List>
          )}
        </DialogContent>
        <DialogActions>
          <Button onClick={handleBrowseClose}>Cancel</Button>
        </DialogActions>
      </Dialog>
    </Stack>


  );
}
