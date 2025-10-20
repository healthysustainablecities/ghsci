import {
    listProjectFilesApiV1ProjectsProjectNameFilesGet,
    uploadProjectFileApiV1ProjectsProjectNameFilesUploadPost,
} from '@/generated/api';
import { Close, CloudUpload } from '@mui/icons-material';
import {
    Alert,
    Box,
    Button,
    CircularProgress,
    Dialog,
    DialogActions,
    DialogContent,
    DialogTitle,
    IconButton,
    InputAdornment,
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
  accept?: string; // deprecated; prefer allowedExtensions
  allowedExtensions?: string[];
  maxSizeBytes?: number;
  label: string;
  projectName: string;
  helperText?: string;
  disabled?: boolean;
  onUploadSuccess?: (path: string) => void;
  onUploadError?: (message: string) => void;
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

// Type for the actual API response structure
interface ApiFileListResponse {
  files?: FileItem[];
}


export default function FileUploadInput({
  value,
  onChange,
  kind,
  accept,
  allowedExtensions,
  maxSizeBytes,
  label,
  projectName,
  helperText,
  disabled = false,
  onUploadSuccess,
  onUploadError,
}: FileUploadInputProps) {
  const [uploading, setUploading] = useState(false);
  const [uploadProgress, setUploadProgress] = useState(0);
  const [browseOpen, setBrowseOpen] = useState(false);
  const [fileList, setFileList] = useState<FileItem[]>([]);
  const [loadingFiles, setLoadingFiles] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Debug: log props when they change
  try {
    // Keep logs lightweight and safe
    // eslint-disable-next-line no-console
    console.debug('[FileUploadInput] props', { projectName, kind, accept, allowedExtensions, value, disabled });
  } catch {}

  // Load existing files for browsing
  const loadFiles = useCallback(async () => {
    if (!projectName) return;

    setLoadingFiles(true);
    setError(null);
    try {
      const response = await listProjectFilesApiV1ProjectsProjectNameFilesGet(projectName, { kind });
      const apiResponse = response as ApiFileListResponse;
      setFileList(apiResponse.files || []);
    } catch (err) {
      setError(`Failed to load files: ${err instanceof Error ? err.message : 'Unknown error'}`);
      setFileList([]);
    } finally {
      setLoadingFiles(false);
    }
  }, [projectName, kind]);

  // Helpers: extensions handling
  const normalizeExtensions = (exts: string[]): string[] =>
    exts
      .map((e) => e.trim())
      .filter(Boolean)
      .map((e) => (e.startsWith('.') ? e.toLowerCase() : `.${e.toLowerCase()}`));

  const effectiveAllowedExts = normalizeExtensions(
    (allowedExtensions && allowedExtensions.length > 0)
      ? allowedExtensions
      : (accept ? accept.split(',') : [])
  );

  const getDropzoneAccept = (exts: string[]) => {
    const primaryMimeForExt: Record<string, string> = {
      '.geojson': 'application/geo+json',
      '.gpkg': 'application/geopackage+sqlite3',
      '.parquet': 'application/parquet',
      '.json': 'application/json',
      '.pbf': 'application/octet-stream',
      '.osm.pbf': 'application/octet-stream',
      '.csv': 'text/csv',
      '.tif': 'image/tiff',
      '.tiff': 'image/tiff',
    };
    return exts.reduce((acc, ext) => {
      const mime = primaryMimeForExt[ext] || 'application/octet-stream';
      if (!acc[mime]) acc[mime] = [];
      if (!acc[mime].includes(ext)) acc[mime].push(ext);
      return acc;
    }, {} as Record<string, string[]>);
  };

  const validateFile = (file: File): string | null => {
    const name = (file.name || '').toLowerCase();
    const matchesExt = effectiveAllowedExts.length === 0
      ? true
      : effectiveAllowedExts.some((ext) => name.endsWith(ext));
    if (!matchesExt) {
      const allowed = effectiveAllowedExts.join(', ');
      return `Invalid file type. Allowed: ${allowed || 'n/a'}`;
    }
    if (typeof maxSizeBytes === 'number' && file.size > maxSizeBytes) {
      return `File too large. Maximum size: ${maxSizeBytes} bytes`;
    }
    return null;
  };

  // Handle file upload
  const onDrop = useCallback(async (acceptedFiles: File[]) => {
    try {
      // eslint-disable-next-line no-console
      console.debug('[FileUploadInput] onDrop', { projectName, acceptedFilesCount: acceptedFiles?.length });
    } catch {}
    // Clear previous error on new action
    setError(null);
    if (!projectName) {
      setError('No active project selected. Create or select a project first.');
      try {

        console.warn('[FileUploadInput] drop ignored: no active project');
      } catch {}
      return;
    }
    if (acceptedFiles.length === 0) return;

    const file = acceptedFiles[0];

    // Client-side validation
    const validationMsg = validateFile(file);
    if (validationMsg) {
      try { console.debug('[FileUploadInput] validation error', validationMsg); } catch {}
      setError(validationMsg);
      onUploadError?.(validationMsg);
      return;
    }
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
          filename: file.name,
        }
      );

      clearInterval(progressInterval);
      setUploadProgress(100);

      // Type the result properly
      const uploadResult = result as UploadResponse;

      // Update the form value with the returned path
      onChange(uploadResult.path);

      try {
        // eslint-disable-next-line no-console
        console.debug('[FileUploadInput] upload success', { returnedPath: uploadResult.path });
      } catch {}

      onUploadSuccess?.(uploadResult.path);

      // Close browse dialog if open
      setBrowseOpen(false);
    } catch (err) {
      const message = `Upload failed: ${err instanceof Error ? err.message : 'Unknown error'}`;
      try { console.error('[FileUploadInput] server error', message); } catch {}
      setError(message);
      onUploadError?.(message);
      try {

        console.error('[FileUploadInput] upload error', err);
      } catch {}
    } finally {
      setUploading(false);
      setUploadProgress(0);
    }
  }, [projectName, kind, onChange]);

  // Handle rejected files (e.g., wrong extension/too large)
  const onDropRejected = useCallback((fileRejections: Array<{ file: File; errors: Array<{ code: string; message: string }> }>) => {
    if (!fileRejections || fileRejections.length === 0) return;
    const first = fileRejections[0];
    const codes = new Set((first?.errors || []).map((e) => e.code));
    const allowed = effectiveAllowedExts.join(', ');

    let msg: string;
    if (codes.has('file-invalid-type')) {
      msg = `Invalid file type. Allowed: ${allowed || 'n/a'}`;
    } else if (codes.has('file-too-large')) {
      msg = typeof maxSizeBytes === 'number'
        ? `File too large. Maximum size: ${maxSizeBytes} bytes`
        : 'File too large.';
    } else if (codes.has('file-too-small')) {
      msg = 'File too small.';
    } else if (codes.has('too-many-files')) {
      msg = 'Only one file can be uploaded at a time.';
    } else {
      const firstErr = first?.errors?.[0]?.message || 'Invalid file.';
      msg = firstErr;
    }

    try { console.debug('[FileUploadInput] onDropRejected', { msg, codes: Array.from(codes), allowed }); } catch {}
    setError(msg);
    onUploadError?.(msg);
  }, [effectiveAllowedExts, onUploadError, maxSizeBytes]);

  const { getRootProps, getInputProps, isDragActive } = useDropzone({
    onDrop,
    onDropRejected,
    accept: getDropzoneAccept(effectiveAllowedExts),
    multiple: false,
    disabled: disabled || uploading || !projectName,
  });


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
      {/* Current file display - only show when a file is selected */}
      {value && (
        <TextField
          fullWidth
          label={label}
          value={value}
          InputProps={{
            readOnly: true,
            endAdornment: (
              <InputAdornment position="end">
                <IconButton
                  aria-label="clear file"
                  size="small"
                  onClick={() => { onChange(''); setError(null); }}
                  disabled={disabled || uploading}
                  edge="end"
                >
                  <Close fontSize="small" />
                </IconButton>
              </InputAdornment>
            ),
          }}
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
          cursor: disabled || uploading || !projectName ? 'not-allowed' : 'pointer',
          opacity: disabled || uploading || !projectName ? 0.6 : 1,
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
                : (!projectName
                  ? 'Select a project to enable uploads'
                  : 'Drag & drop a file here, or click to select')
              }
            </Typography>
            <Typography variant="caption" color="text.secondary">
              Accepted: {effectiveAllowedExts.length ? effectiveAllowedExts.join(', ') : accept}
            </Typography>
          </Stack>
        )}
      </Box>


      {/* Inline, dismissible error */}
      {error && (
        <Alert severity="error" onClose={() => setError(null)} sx={{ mt: 1 }}>
          {error}
        </Alert>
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
